"""M06-5, second security review: the idempotency digest is keyed (B1), a blank secret is never
sent and the next signing secret has its own action (B2), one attempt has a hard total time (N1),
a queued message is rechecked when sent (N2), a bad webhook port is a field error (N3), the secret
search covers the mail-server tables (N4), the channel list reads no header value (N5)."""

import hashlib
import json
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from rest_framework.test import APIClient

from base.accounts.models import IdempotencyRecord, User
from base.audit.models import AuditEvent
from base.mail_server import services as mail
from base.mail_server.models import MailServer
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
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
PASSWORD = "sec2-smtp-password-m065"
HEADER_SECRET = "sec2-header-value-m065"


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("sec2-admin"))
    return client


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


def hook_body(**extra: Any) -> dict[str, Any]:
    return {
        "name": "Hook",
        "kind": "webhook",
        "url": "https://93.184.216.34/hook",
        "signing_secret": SPEC_SECRET,
        **extra,
    }


# B1 ----------------------------------------------------------------------------------------


def plain_digest(path: str, data: dict[str, Any]) -> str:
    request = {"m": "POST", "p": path, "d": data}
    return hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest()


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (SERVERS, server_body()),
        (CHANNELS, hook_body(headers=[{"name": "X-Team", "value": HEADER_SECRET}])),
    ],
    ids=["mail server", "webhook channel"],
)
def test_the_stored_request_digest_is_keyed_and_replay_and_conflict_still_work(api, path, body):
    first = api.post(path, body, format="json", headers={"Idempotency-Key": "sec2-key"})
    assert first.status_code == 201, first.content
    stored = IdempotencyRecord.objects.get(key="sec2-key").request_hash
    assert len(stored) == 64 and stored != plain_digest(path, body)
    again = api.post(path, body, format="json", headers={"Idempotency-Key": "sec2-key"})
    assert again.status_code == 201 and again["Idempotent-Replayed"] == "true"
    assert again.json()["id"] == first.json()["id"]
    other = api.post(
        path, {**body, "name": "Other"}, format="json", headers={"Idempotency-Key": "sec2-key"}
    )
    assert other.status_code == 409


# B2 ----------------------------------------------------------------------------------------


def test_a_blank_password_is_refused_so_the_form_must_leave_it_out(api):
    """The server keeps refusing `""`: the re-entry checks test `"password" not in attrs`."""
    pk = api.post(SERVERS, server_body(), format="json").json()["id"]
    assert api.patch(f"{SERVERS}{pk}", {"password": ""}, format="json").status_code == 400
    changed = api.patch(f"{SERVERS}{pk}", {"name": "Renamed"}, format="json")
    assert changed.status_code == 200 and changed.json()["has_password"] is True


def test_a_blank_next_signing_secret_is_refused_and_the_action_removes_it(api):
    pk = api.post(CHANNELS, hook_body(signing_secret_next=SPEC_SECRET), format="json").json()["id"]
    channel = mod("models").Channel.objects.get(pk=pk)
    assert (
        api.patch(f"{CHANNELS}{pk}", {"signing_secret_next": ""}, format="json").status_code == 400
    )
    assert channel.has_secret("signing_secret_next")  # a rotation in progress stays

    shown = api.get(f"{CHANNELS}{pk}").json()["actions"]["remove_next_secret"]
    assert shown["allowed"] is True
    done = api.post(f"{CHANNELS}{pk}/actions/remove_next_secret", {}, format="json")
    assert done.status_code == 200, done.content
    assert not channel.has_secret("signing_secret_next") and channel.has_secret("signing_secret")
    assert AuditEvent.objects.filter(action="monitoring.channel_next_secret_removed").exists()

    assert api.get(f"{CHANNELS}{pk}").json()["actions"]["remove_next_secret"]["allowed"] is False
    again = api.post(f"{CHANNELS}{pk}/actions/remove_next_secret", {}, format="json")
    assert again.status_code >= 400


def test_a_webhook_save_without_the_next_secret_keeps_it(api):
    pk = api.post(CHANNELS, hook_body(signing_secret_next=SPEC_SECRET), format="json").json()["id"]
    assert api.patch(f"{CHANNELS}{pk}", {"name": "Renamed"}, format="json").status_code == 200
    assert mod("models").Channel.objects.get(pk=pk).has_secret("signing_secret_next")


# N1 ----------------------------------------------------------------------------------------


@contextmanager
def dripping_server(speak: bytes, *, tls: bool, directory: Path, monkeypatch: Any):
    """Accepts, then sends one byte every quarter second for ten seconds and never a full reply."""
    context = None
    if tls:
        cert, key = _certificate(directory)
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    stop = threading.Event()

    def drip(raw: socket.socket) -> None:
        try:
            conn = context.wrap_socket(raw, server_side=True) if context else raw
            if tls:
                conn.recv(65536)
            for byte in speak:
                if stop.is_set():
                    break
                conn.sendall(bytes([byte]))
                time.sleep(0.25)
        except OSError:
            pass

    def serve() -> None:
        while not stop.is_set():
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=drip, args=(raw,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()


def test_a_webhook_receiver_that_drips_bytes_is_cut_off_at_three_times_the_timeout(
    tmp_path, monkeypatch
):
    with dripping_server(b" " * 40, tls=True, directory=tmp_path, monkeypatch=monkeypatch) as port:
        channel = webhook_channel(f"https://127.0.0.1:{port}", timeout=1)
        started = time.monotonic()
        result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
    assert not result.ok and result.error == "Timed out."
    assert 2.5 < time.monotonic() - started < 5


def test_an_smtp_server_that_drips_its_greeting_is_cut_off_at_three_times_the_timeout(
    tmp_path, monkeypatch
):
    with dripping_server(
        b"220 " + b"x" * 40, tls=False, directory=tmp_path, monkeypatch=monkeypatch
    ) as port:
        server = MailServer.objects.create(
            name="drip",
            host="127.0.0.1",
            port=port,
            security="none",
            from_address="a@example.com",
            timeout=1,
        )
        started = time.monotonic()
        sent = mail.deliver(server, "to@example.com", "s", "b")
    assert not sent.ok and "Timed out" in sent.error
    assert 2.5 < time.monotonic() - started < 5


# N2 ----------------------------------------------------------------------------------------


@pytest.fixture
def queued():
    ensure_roles()
    contract = mod("channels.contract")
    sent: list[Any] = []
    contract.register(sample_kind_class(sent))
    _, _, env = make_world()
    people = [make_admin("sec2-a"), make_admin("sec2-b")]
    channel = make_channel("sample_chat", "Chat")
    mod("dispatch").dispatch(make_incident(env), "opened")
    yield sent, env, people, channel
    contract.unregister("sample_chat")


def test_a_person_deactivated_after_queueing_is_skipped_with_a_reason(queued):
    sent, _, (gone, kept), channel = queued
    User.objects.filter(pk=gone.pk).update(is_active=False)
    mod("delivery").send_due()
    skipped = mod("models").Delivery.objects.get(channel=channel, recipient_user=gone)
    assert skipped.state == "skipped" and skipped.last_error and skipped.next_attempt_at is None
    assert [r.pk for _, _, r in sent] == [kept.pk]


def test_a_person_who_muted_the_environment_after_queueing_is_skipped(queued):
    sent, env, (muted, kept), channel = queued
    mod("models").AlertMute.objects.create(user=muted, environment=env)
    mod("delivery").send_due()
    row = mod("models").Delivery.objects.get(channel=channel, recipient_user=muted)
    assert row.state == "skipped" and row.last_error
    assert [r.pk for _, _, r in sent] == [kept.pk]


# N3 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("port", ["99999", "0x1", "-1"])
def test_a_bad_port_in_the_webhook_url_is_a_field_error(api, port):
    from monitoring.channels.target_check import TargetRefused, check_target

    with pytest.raises(TargetRefused):
        check_target(f"https://93.184.216.34:{port}/hook")
    made = api.post(CHANNELS, hook_body(url=f"https://93.184.216.34:{port}/hook"), format="json")
    assert made.status_code == 400 and "url" in made.json()


# N4 ----------------------------------------------------------------------------------------


def test_the_password_is_in_no_mail_server_table(api):
    made = api.post(SERVERS, server_body(), format="json")
    assert made.status_code == 201, made.content
    api.post(f"{SERVERS}{made.json()['id']}/actions/send_test", {}, format="json")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public' "
            "AND table_name LIKE 'mail\\_server\\_%'"
        )
        tables = [name for (name,) in cursor.fetchall()]
        assert "mail_server_mailserver" in tables  # the search looks where the server lives
        text = ""
        for table in tables:
            cursor.execute(f'SELECT row_to_json(t)::text FROM "{table}" t')
            text += "\n".join(row for (row,) in cursor.fetchall())
    assert PASSWORD not in text


# N5 ----------------------------------------------------------------------------------------


def test_listing_channels_reads_no_header_value(api, monkeypatch):
    api.post(
        CHANNELS, hook_body(headers=[{"name": "X-Team", "value": HEADER_SECRET}]), format="json"
    )

    def refuse(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("a value was decrypted for the list")

    monkeypatch.setattr("base.vault.services.get", refuse)
    listed = api.get(CHANNELS)
    assert listed.status_code == 200, listed.content
    hook = next(row for row in listed.json()["results"] if row["name"] == "Hook")
    assert "x-team" in hook["secrets_set"]


# N6 ----------------------------------------------------------------------------------------
