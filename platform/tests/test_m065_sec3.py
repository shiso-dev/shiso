"""M06-5, third security review: a send that was given up sends nothing, whatever phase it was in
(1); a receiver's own words never reach a stored error (2); a queued message is rechecked for an
extra recipient and for a deleted person (3, 4) and for a grant or an environment that moved (5);
a new webhook address asks again for the next secret (6); a mail server's password can be removed
(7); a subject has no line break (9); the secrets stored carry their labels (12); the address check
refuses more IPv6 forms."""

import http.client
import smtplib
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts.models import Grant, Role, User
from base.audit.models import AuditEvent
from base.mail_server import services as mail
from base.mail_server.models import MailServer
from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tests.m02_world import ensure_roles
from monitoring.models.channel import HEADER_PREFIX
from monitoring.tests.alerts_helpers import make_incident as alerts_incident
from monitoring.tests.channel_helpers import (
    SPEC_SECRET,
    _certificate,
    make_channel,
    make_incident,
    make_message,
    make_world,
    mod,
    sample_kind_class,
    webhook_channel,
)

pytestmark = pytest.mark.django_db
SERVERS = "/api/v1/models/mail_server.mailserver/"
CHANNELS = "/api/v1/models/monitoring.channel/"
LIMIT = 2  # seconds: the time limit of every attempt below
STEP = 1.2  # each step of a slow peer takes this long: inside LIMIT alone, over it together
PASSWORD = "sec3-smtp-password-m065"
HEADER_VALUE = "sec3-header-value-m065"


@pytest.fixture
def one_timeout_in_total(monkeypatch: Any) -> None:
    """The whole attempt gets LIMIT, not three times LIMIT: these tests are about the give-up."""
    monkeypatch.setattr(mail, "TOTAL_FACTOR", 1)


# ---- peers on 127.0.0.1 that count what reached them and whether the client hung up ------------


class Peer:
    def __init__(self) -> None:
        self.messages: list[bytes] = []
        self.requests: list[bytes] = []
        self.accepted = 0
        self.closed = 0  # connections whose handler ended (the client hung up, or it finished)
        self.sent = 0  # bytes a flooding peer got out
        self.port = 0


def wait_for(condition: Callable[[], bool], seconds: float = 8) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


@contextmanager
def peer(
    handle: Callable[[socket.socket, Peer], None],
    *,
    tls: tuple[Path, Any] | None = None,
    pause_before_tls: float = 0,
) -> Iterator[Peer]:
    """`handle(conn, peer)` runs for every accepted connection; `closed` counts the ends."""
    found = Peer()
    context = None
    if tls is not None:
        directory, monkeypatch = tls
        cert, key = _certificate(directory)
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    found.port = listener.getsockname()[1]
    stop = threading.Event()

    def serve(raw: socket.socket) -> None:
        found.accepted += 1
        try:
            conn = raw
            if context is not None:
                time.sleep(pause_before_tls)
                conn = context.wrap_socket(raw, server_side=True)
            handle(conn, found)
        except (OSError, ssl.SSLError):
            pass
        finally:
            raw.close()
            found.closed += 1

    def accept() -> None:
        while not stop.is_set():
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(raw,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    try:
        yield found
    finally:
        stop.set()
        listener.close()


def smtp_talk(conn: socket.socket, found: Peer, *, late_answer: float = 0) -> None:
    """The part after the greeting: a plain server that takes one message."""
    reader = conn.makefile("rb")
    while line := reader.readline():
        word = line.split(b" ")[0].strip().upper()
        if word == b"EHLO":
            conn.sendall(b"250 ok\r\n")
        elif word == b"DATA":
            conn.sendall(b"354 go\r\n")
            body = b""
            while (data := reader.readline()) not in (b".\r\n", b""):
                body += data
            found.messages.append(body)
            time.sleep(late_answer)
            conn.sendall(b"250 queued\r\n")
        elif word == b"QUIT":
            conn.sendall(b"221 bye\r\n")
            return
        else:
            conn.sendall(b"250 ok\r\n")


def greet_in_two_lines(conn: socket.socket, found: Peer) -> None:
    time.sleep(STEP)
    conn.sendall(b"220-first line\r\n")
    time.sleep(STEP)
    conn.sendall(b"220 second line\r\n")


def greet_late(conn: socket.socket, found: Peer) -> None:
    time.sleep(STEP)
    conn.sendall(b"220 ready\r\n")


def greet_at_once(conn: socket.socket, found: Peer) -> None:
    conn.sendall(b"220 ready\r\n")


def greet_in_drips(conn: socket.socket, found: Peer) -> None:
    for byte in b"220 " + b"x" * 60:
        conn.sendall(bytes([byte]))
        time.sleep(0.25)


def greet_in_a_flood(conn: socket.socket, found: Peer) -> None:
    line = b"220-" + b"x" * 1000 + b"\r\n"
    while True:
        conn.sendall(line)
        found.sent += len(line)


def smtp_handler(
    greet: Callable[[socket.socket, Peer], None], **kw: Any
) -> Callable[[socket.socket, Peer], None]:
    def handle(conn: socket.socket, found: Peer) -> None:
        greet(conn, found)
        smtp_talk(conn, found, **kw)

    return handle


def server_for(found: Peer, security: str = "none", timeout: int = LIMIT) -> MailServer:
    return MailServer.objects.create(
        name=f"peer-{found.port}",
        host="127.0.0.1",
        port=found.port,
        security=security,
        from_address="shiso@example.com",
        timeout=timeout,
    )


def slow_connect(monkeypatch: Any, seconds: float) -> None:
    """The name lookup / TCP connect is slow: every connection is made `seconds` late."""
    real = socket.create_connection

    def late(*args: Any, **kwargs: Any) -> socket.socket:
        time.sleep(seconds)
        return real(*args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", late)


def threads_now() -> int:
    """Attempt threads alive (`run_within` names them); the test peers' own threads are not."""
    return sum(t.name == "run_within" for t in threading.enumerate())


def gone_quietly(found: Peer, before: int) -> None:
    """The abandoned attempt ended: its thread, and its connection (the peer saw the hang-up)."""
    assert wait_for(lambda: found.closed >= found.accepted and found.accepted >= 1), "socket left"
    assert wait_for(lambda: threads_now() <= before), "thread left"


# ---- 1. SMTP: nothing is sent after "Timed out." -----------------------------------------------

SMTP_CASES = {
    "a two-line greeting, each line inside the limit": (greet_in_two_lines, "none", 0),
    "a slow TLS handshake and then a slow greeting": (greet_late, "ssl", STEP),
    "a slow name lookup": (greet_at_once, "none", 0),
    "a greeting that drips": (greet_in_drips, "none", 0),
}


@pytest.mark.usefixtures("one_timeout_in_total")
@pytest.mark.parametrize(("greet", "security", "tls_pause"), SMTP_CASES.values(), ids=SMTP_CASES)
def test_a_mail_attempt_that_was_given_up_sends_nothing_and_leaves_nothing(
    greet, security, tls_pause, tmp_path, monkeypatch, request
):
    if "name lookup" in request.node.callspec.id:
        slow_connect(monkeypatch, LIMIT + 0.5)
    before = threads_now()
    tls = (tmp_path, monkeypatch) if security == "ssl" else None
    with peer(smtp_handler(greet), tls=tls, pause_before_tls=tls_pause) as found:
        server = server_for(found, security)
        started = time.monotonic()
        sent = mail.deliver(server, "to@example.com", "s", "b")
        assert not sent.ok and sent.error == "Timed out. Check the host, the port and the firewall."
        assert time.monotonic() - started < LIMIT + 1.5
        gone_quietly(found, before)
        assert found.messages == []


def test_a_flooding_greeting_is_cut_off_by_a_size_cap_long_before_the_limit(monkeypatch):
    before = threads_now()
    with peer(smtp_handler(greet_in_a_flood)) as found:
        server = server_for(found, timeout=6)
        started = time.monotonic()
        sent = mail.deliver(server, "to@example.com", "s", "b")
        assert not sent.ok and time.monotonic() - started < 3
        gone_quietly(found, before)
    assert found.sent < 16 * 1024 * 1024 and found.messages == []


def test_an_answer_that_comes_after_the_message_was_handed_over_says_it_may_have_arrived():
    """The last moment: the server has the message, and its 250 is late. That cannot be undone;
    the record says so (the delivery is retried: a duplicate is possible, a lost alert is not)."""
    with peer(smtp_handler(greet_at_once, late_answer=LIMIT + 1)) as found:
        sent = mail.deliver(server_for(found), "to@example.com", "s", "b")
    assert not sent.ok and "may have been delivered" in sent.error
    assert len(found.messages) == 1


# ---- 1. webhook: nothing is sent after "Timed out." --------------------------------------------


def https_handler(conn: socket.socket, found: Peer) -> None:
    data = b""
    while b"\r\n\r\n" not in data:
        if not (chunk := conn.recv(65536)):
            return
        data += chunk
    found.requests.append(data)
    head, _, body = data.partition(b"\r\n\r\n")
    length = int(head.lower().split(b"content-length:")[1].split(b"\r\n")[0])
    while len(body) < length:  # a close with unread bytes would reset the connection
        body += conn.recv(65536)
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")


WEBHOOK_CASES = {
    "a slow connect": (LIMIT + 0.5, 0),
    "a slow connect and a slow TLS handshake": (STEP, STEP),
}


@pytest.mark.usefixtures("one_timeout_in_total")
@pytest.mark.parametrize(("connect_late", "tls_pause"), WEBHOOK_CASES.values(), ids=WEBHOOK_CASES)
def test_a_webhook_attempt_that_was_given_up_sends_nothing_and_leaves_nothing(
    connect_late, tls_pause, tmp_path, monkeypatch
):
    slow_connect(monkeypatch, connect_late)
    before = threads_now()
    with peer(https_handler, tls=(tmp_path, monkeypatch), pause_before_tls=tls_pause) as found:
        channel = webhook_channel(f"https://127.0.0.1:{found.port}", timeout=LIMIT)
        result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
        assert not result.ok and result.error == "Timed out."
        gone_quietly(found, before)
        assert found.requests == []


# ---- a slow but healthy server: each step inside the timeout, the whole send over it ------------


def test_a_slow_mail_server_gets_three_times_its_timeout(tmp_path, monkeypatch):
    tls = (tmp_path, monkeypatch)
    with peer(smtp_handler(greet_late), tls=tls, pause_before_tls=STEP) as found:
        sent = mail.deliver(server_for(found, "ssl"), "to@example.com", "s", "b")
    assert sent.ok, sent.error
    assert len(found.messages) == 1


def test_a_slow_webhook_receiver_gets_three_times_its_timeout(tmp_path, monkeypatch):
    slow_connect(monkeypatch, STEP)
    with peer(https_handler, tls=(tmp_path, monkeypatch), pause_before_tls=STEP) as found:
        channel = webhook_channel(f"https://127.0.0.1:{found.port}", timeout=LIMIT)
        result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
    assert result.ok, result.error
    assert len(found.requests) == 1


def test_one_step_over_the_timeout_still_fails():
    def greet(conn: socket.socket, found: Peer) -> None:
        time.sleep(LIMIT + 1)

    with peer(smtp_handler(greet)) as found:
        started = time.monotonic()
        sent = mail.deliver(server_for(found), "to@example.com", "s", "b")
        assert not sent.ok and sent.error == "Timed out. Check the host, the port and the firewall."
        assert time.monotonic() - started < LIMIT + 1


def test_a_whole_send_ends_before_its_retry_can_start():
    assert mail.total_seconds(10) == 30
    assert mail.total_seconds(mail.MAX_TIMEOUT) < 60  # the shortest retry step is one minute


def test_each_row_of_a_long_run_is_claimed_at_the_time_it_is_claimed(monkeypatch):
    """At the run's start time instead, a row's retry could be due while it is still sent."""
    delivery = mod("delivery")
    start = timezone.now()
    asked: list[Any] = []

    def claim(now: Any) -> Any:
        asked.append(now)
        return object() if len(asked) < 3 else None

    monkeypatch.setattr(
        delivery.timezone, "now", lambda: start + timedelta(seconds=55 * len(asked))
    )
    monkeypatch.setattr(delivery, "claim", claim)
    monkeypatch.setattr(delivery.recipients, "skip_reason", lambda row: "")
    monkeypatch.setattr(delivery, "attempt", lambda row: None)
    monkeypatch.setattr(delivery, "settle", lambda row, result, now: None)
    delivery.send_due()
    assert asked == [start, start + timedelta(seconds=55), start + timedelta(seconds=110)]


# ---- 2. a receiver's own words never reach a stored error --------------------------------------


def echoing_handler(conn: socket.socket, found: Peer) -> None:
    data = b""
    while b"\r\n\r\n" not in data:
        if not (chunk := conn.recv(65536)):
            return
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    length = int(next(x for x in lines if x.lower().startswith(b"content-length:")).split(b":")[1])
    while len(body) < length:  # read it all, or the close resets the connection and eats the reply
        body += conn.recv(65536)
    value = next(line for line in lines if line.lower().startswith(b"x-team:"))
    conn.sendall(b"not http, and it echoes " + value + b"\r\n\r\n")


def echoing_channel(found: Peer) -> Any:
    return make_channel(
        "webhook",
        url=f"https://127.0.0.1:{found.port}/hook",
        allow_private=True,
        secrets={"signing_secret": SPEC_SECRET, HEADER_PREFIX + "x-team": HEADER_VALUE},
    )


def test_a_reply_that_is_not_http_is_a_failed_send_that_repeats_none_of_its_text(
    tmp_path, monkeypatch
):
    with peer(echoing_handler, tls=(tmp_path, monkeypatch)) as found:
        channel = echoing_channel(found)
        result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
    assert not result.ok and HEADER_VALUE not in result.error
    assert result.error == "BadStatusLine: could not connect or send"


def test_the_heartbeat_survives_a_reply_that_is_not_http(tmp_path, monkeypatch):
    from base.configuration.models import Setting
    from base.configuration.values import forget

    with peer(echoing_handler, tls=(tmp_path, monkeypatch)) as found:
        channel = echoing_channel(found)
        Setting.objects.filter(key="monitoring.heartbeat_channel").update(value=channel.name)
        forget()
        assert mod("heartbeat").send_heartbeat() is False


def test_a_status_line_error_of_http_client_is_caught_not_raised(monkeypatch):
    """Every http.client error (BadStatusLine, IncompleteRead, LineTooLong) is one failed send."""

    def refuse(self: Any, *args: Any) -> None:
        raise http.client.LineTooLong("header line")

    connection = mod("channels.webhook").PinnedConnection
    monkeypatch.setattr(connection, "connect", lambda self: None)
    monkeypatch.setattr(connection, "request", refuse)
    channel = webhook_channel("https://93.184.216.34", allow_private=False)
    result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
    assert not result.ok and "LineTooLong" in result.error


# ---- 3, 4, 5. a queued message is rechecked ----------------------------------------------------


@pytest.fixture
def queued():
    ensure_roles()
    contract = mod("channels.contract")
    sent: list[Any] = []
    contract.register(sample_kind_class(sent))
    client, project, env = make_world()
    people = [make_admin("sec3-a"), make_admin("sec3-b")]
    channel = make_channel("sample_chat", "Chat")
    incident = make_incident(env)
    mod("dispatch").dispatch(incident, "opened")
    yield sent, env, people, channel, incident
    contract.unregister("sample_chat")


def row_of(**where: Any) -> Any:
    return mod("models").Delivery.objects.get(**where)


def scoped_person(world: Any, name: str = "sec3-ops") -> Any:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key="operations"), client=world.a)
    return user


@pytest.fixture
def scoped_queue(world):
    contract = mod("channels.contract")
    sent: list[Any] = []
    contract.register(sample_kind_class(sent))
    ops = scoped_person(world)
    channel = make_channel("sample_chat", "Chat")
    incident = alerts_incident(environment=world.envs["A1-stg"])
    mod("dispatch").dispatch(incident, "opened")
    assert row_of(channel=channel, recipient_user=ops).state == "queued"
    yield sent, ops, channel, incident
    contract.unregister("sample_chat")


def test_a_person_whose_scoped_grant_was_removed_after_queueing_is_skipped(world, scoped_queue):
    sent, ops, channel, _ = scoped_queue
    Grant.objects.filter(user=ops).delete()
    mod("delivery").send_due()
    row = row_of(channel=channel, recipient_user=ops)
    assert row.state == "skipped" and row.last_error and sent == []


def test_a_person_whose_incident_moved_to_another_clients_environment_is_skipped(
    world, scoped_queue
):
    sent, ops, channel, incident = scoped_queue
    mod("models").Incident.objects.filter(pk=incident.pk).update(environment=world.envs["B1-stg"])
    mod("delivery").send_due()
    row = row_of(channel=channel, recipient_user=ops)
    assert row.state == "skipped" and row.last_error and sent == []


def test_a_person_who_still_has_the_grant_is_sent_the_message(world, scoped_queue):
    sent, ops, channel, _ = scoped_queue
    mod("delivery").send_due()
    assert row_of(channel=channel, recipient_user=ops).state == "sent" and len(sent) == 1


@pytest.fixture
def extra_queued():
    ensure_roles()
    contract = mod("channels.contract")
    sent: list[Any] = []
    contract.register(sample_kind_class(sent))
    _, project, env = make_world()
    chat = make_channel("sample_chat", "Chat")
    extra = mod("models").AlertRecipient.objects.create(channel=chat, environment=env)
    incident = make_incident(env)
    mod("dispatch").dispatch(incident, "opened")
    yield sent, env, project, chat, extra, incident
    contract.unregister("sample_chat")


def extra_row(chat: Any) -> Any:
    return mod("models").Delivery.objects.get(channel=chat, recipient__isnull=False)


def test_an_extra_recipient_removed_after_queueing_is_skipped(extra_queued):
    sent, _, _, chat, extra, _ = extra_queued
    extra.delete()
    mod("delivery").send_due()
    row = mod("models").Delivery.objects.get(channel=chat)
    assert row.state == "skipped" and row.last_error and sent == []


def test_a_message_queued_for_a_webhook_does_not_follow_the_recipient_to_an_email_address(
    extra_queued,
):
    sent, _, _, chat, extra, _ = extra_queued
    mod("models").AlertRecipient.objects.filter(pk=extra.pk).update(
        channel=None, address="new@example.com"
    )
    mod("delivery").send_due()
    assert extra_row(chat).state == "skipped" and sent == []


def test_an_extra_recipient_moved_to_another_environment_is_skipped(extra_queued):
    sent, env, project, chat, extra, _ = extra_queued
    elsewhere = Environment.objects.create(
        project=project, client=project.client, name="Elsewhere", kind="staging"
    )
    mod("models").AlertRecipient.objects.filter(pk=extra.pk).update(environment=elsewhere)
    mod("delivery").send_due()
    assert extra_row(chat).state == "skipped" and sent == []


def test_an_extra_recipient_pointed_at_another_channel_is_skipped(extra_queued):
    sent, _, _, chat, extra, _ = extra_queued
    other = make_channel("sample_chat", "Other chat")
    mod("models").AlertRecipient.objects.filter(pk=extra.pk).update(channel=other)
    mod("delivery").send_due()
    assert extra_row(chat).state == "skipped" and sent == []


def test_an_extra_recipient_that_still_applies_is_sent(extra_queued):
    sent, _, _, chat, _, _ = extra_queued
    mod("delivery").send_due()
    assert extra_row(chat).state == "sent" and len(sent) == 1


def test_a_deleted_person_is_skipped_not_sent_to_nobody(queued):
    sent, _, (gone, kept), channel, _ = queued
    row = row_of(channel=channel, recipient_user=gone)
    gone.delete()
    row.refresh_from_db()
    assert row.recipient_user is None and row.recipient is None
    mod("delivery").send_due()
    row.refresh_from_db()
    assert row.state == "skipped" and row.last_error
    assert [r.pk for _, _, r in sent] == [kept.pk]


# ---- 6. a new webhook address asks again for the next secret -----------------------------------


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("sec3-admin"))
    return client


def hook_body(**extra: Any) -> dict[str, Any]:
    return {
        "name": "Hook",
        "kind": "webhook",
        "url": "https://93.184.216.34/hook",
        "signing_secret": SPEC_SECRET,
        **extra,
    }


def test_a_new_address_asks_again_for_the_next_secret_and_never_deletes_it(api):
    pk = api.post(CHANNELS, hook_body(signing_secret_next=SPEC_SECRET), format="json").json()["id"]
    channel = mod("models").Channel.objects.get(pk=pk)
    moved = {"url": "https://93.184.216.35/hook", "signing_secret": SPEC_SECRET}
    refused = api.patch(f"{CHANNELS}{pk}", moved, format="json")
    assert refused.status_code == 400 and "signing_secret_next" in refused.json()
    assert channel.has_secret("signing_secret_next")  # nothing was deleted
    again = api.patch(
        f"{CHANNELS}{pk}", {**moved, "signing_secret_next": SPEC_SECRET}, format="json"
    )
    assert again.status_code == 200 and channel.has_secret("signing_secret_next")


def test_a_new_address_after_the_next_secret_was_removed_needs_only_the_main_secret(api):
    pk = api.post(CHANNELS, hook_body(signing_secret_next=SPEC_SECRET), format="json").json()["id"]
    assert (
        api.post(f"{CHANNELS}{pk}/actions/remove_next_secret", {}, format="json").status_code == 200
    )
    moved = {"url": "https://93.184.216.35/hook", "signing_secret": SPEC_SECRET}
    assert api.patch(f"{CHANNELS}{pk}", moved, format="json").status_code == 200


def test_the_next_secret_help_says_what_a_new_address_needs():
    text = (Path(__file__).parents[1] / "monitoring/views/monitoring_channel_views.xml").read_text()
    field = next(line for line in text.splitlines() if 'name="signing_secret_next"' in line)
    assert "new URL" in field and "Remove next secret" in field


# ---- 7. "Remove password" on a mail server -----------------------------------------------------


def server_body(**extra: Any) -> dict[str, Any]:
    return {
        "name": "Main",
        "host": "smtp.partner.example.com",
        "port": 587,
        "security": "starttls",
        "user": "mailer",
        "from_address": "shiso@example.com",
        "password": PASSWORD,
        **extra,
    }


def test_remove_password_is_a_gear_action_that_is_audited_without_the_value(api):
    pk = api.post(SERVERS, server_body(), format="json").json()["id"]
    shown = api.get(f"{SERVERS}{pk}").json()["actions"]["remove_password"]
    assert shown["allowed"] is True
    done = api.post(f"{SERVERS}{pk}/actions/remove_password", {}, format="json")
    assert done.status_code == 200, done.content
    server = MailServer.objects.get(pk=pk)
    assert not server.has_password() and server.read_password() == ""
    event = AuditEvent.objects.get(action="mailserver.password_removed")
    assert PASSWORD not in str(event.detail) and event.target_id == str(pk)
    assert api.get(f"{SERVERS}{pk}").json()["actions"]["remove_password"]["allowed"] is False
    assert api.post(f"{SERVERS}{pk}/actions/remove_password", {}, format="json").status_code >= 400


def test_security_none_needs_the_password_removed_first_for_a_remote_host(api):
    pk = api.post(SERVERS, server_body(), format="json").json()["id"]
    assert api.patch(f"{SERVERS}{pk}", {"security": "none"}, format="json").status_code == 400
    assert api.post(f"{SERVERS}{pk}/actions/remove_password", {}, format="json").status_code == 200
    assert api.patch(f"{SERVERS}{pk}", {"security": "none"}, format="json").status_code == 200


def test_a_person_who_is_not_an_administrator_cannot_remove_the_password(api):
    pk = api.post(SERVERS, server_body(), format="json").json()["id"]
    other = APIClient()
    other.force_authenticate(make_user("sec3-plain"))
    denied = other.post(f"{SERVERS}{pk}/actions/remove_password", {}, format="json")
    assert denied.status_code in (403, 404) and MailServer.objects.get(pk=pk).has_password()


def test_the_mail_server_form_offers_remove_password_only_while_one_is_stored():
    text = (
        Path(__file__).parents[1] / "base/mail_server/views/mail_server_mailserver_views.xml"
    ).read_text()
    button = next(line for line in text.splitlines() if 'name="remove_password"' in line)
    assert "has_password" in text.split(button)[1].split("/>")[0]


# ---- 9. a line break in an environment name ----------------------------------------------------


@pytest.mark.parametrize("name", ["Prod\r\nBcc: x@example.com", "Prod\nQA", "Prod\t\t QA  two"])
def test_the_subject_has_no_line_break_or_run_of_spaces(name):
    subject = mod("channels.email").subject_of(make_message(environment=name))
    assert "\n" not in subject and "\r" not in subject and "\t" not in subject
    assert "  " not in subject and subject.startswith("SHISO critical: health down on Prod")


# ---- 12. "Secrets stored" shows the labels -----------------------------------------------------


def test_secrets_stored_lists_the_field_labels_and_the_header_names(api):
    body = hook_body(
        signing_secret_next=SPEC_SECRET, headers=[{"name": "X-Team", "value": HEADER_VALUE}]
    )
    pk = api.post(CHANNELS, body, format="json").json()["id"]
    shown = api.get(f"{CHANNELS}{pk}").json()["secrets_set"]
    assert shown == ["Signing secret", "Next signing secret", "x-team"]


def test_the_secret_labels_are_the_ones_the_form_shows():
    text = (Path(__file__).parents[1] / "monitoring/views/monitoring_channel_views.xml").read_text()
    from monitoring.settings_api import ChannelSerializer

    for name in ("signing_secret", "signing_secret_next"):
        label = ChannelSerializer().fields[name].label
        assert f'name="{name}" string="{label}"' in text


# ---- SSRF: more IPv6 forms ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "[::127.0.0.1]",  # IPv4-compatible
        "[::ffff:0:127.0.0.1]",  # IPv4-translated
        "[::ffff:0:10.0.0.1]",
        "[fec0::1]",  # site-local
        "[5f00::1]",  # segment routing
        "[64:ff9b::7f00:1]",
    ],
)
def test_more_ipv6_forms_that_reach_a_local_or_private_host_are_refused(host):
    target_check = mod("channels.target_check")
    with pytest.raises(target_check.TargetRefused):
        target_check.check_target(f"https://{host}/hook")


def test_a_public_ipv6_address_is_still_accepted():
    target_check = mod("channels.target_check")
    assert target_check.check_target("https://[2606:4700:4700::1111]/hook").addresses


# keep the imports honest for the names only some tests use
_ = (smtplib, User)
