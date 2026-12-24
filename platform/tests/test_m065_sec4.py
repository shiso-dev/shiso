"""M06-5, fourth security review: a slow receiver does not hold back alerts never tried, and one
run ends in time for the heartbeat (1); a mail server's echo of the password is never kept (2);
one webhook attempt posts once (3); a queued message does not follow a recipient that became an
email address (4); the name lookup is inside the time limit (5); a message the server took is
reported as taken (6)."""

import base64
import logging
import socket
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.mail_server import services as mail
from monitoring.tests.channel_helpers import make_incident, make_world, mod, webhook_channel

from .test_m065_sec3 import LIMIT, Peer, peer, server_for

pytestmark = pytest.mark.django_db
PASSWORD = "sec4-smtp-password-m065"


def smtp_answers(
    special: dict[bytes, Callable[[socket.socket, bytes], None]],
) -> Callable[[socket.socket, Peer], None]:
    """A plain SMTP server that hands the named commands (b"." is the end of a message) to the
    test's own function and then hangs up."""

    def handle(conn: socket.socket, found: Peer) -> None:
        conn.sendall(b"220 ready\r\n")
        reader = conn.makefile("rb")
        while line := reader.readline():
            word = line.split(b" ")[0].strip().upper()
            if word == b"DATA":
                conn.sendall(b"354 go\r\n")
                while reader.readline() not in (b".\r\n", b""):
                    pass
                found.messages.append(b"one")
                word = b"."
            if word in special:
                return special[word](conn, line)
            conn.sendall(b"250-ok\r\n250 AUTH PLAIN\r\n" if word == b"EHLO" else b"250 ok\r\n")

    return handle


# ---- 1. fair order, and a run that ends -------------------------------------------------------


def queued(channel: Any, incident: Any, attempts: int) -> Any:
    return mod("models").Delivery.objects.create(
        channel=channel,
        incident=incident,
        message_kind="opened",
        state="failed" if attempts else "queued",
        attempts=attempts,
        next_attempt_at=timezone.now() - timedelta(minutes=1) if attempts else None,
    )


def test_an_alert_never_tried_goes_before_an_older_one_that_failed():
    channel, incident = webhook_channel("https://93.184.216.34"), make_incident(make_world()[2])
    failed, fresh = queued(channel, incident, 2), queued(channel, incident, 0)
    assert failed.pk < fresh.pk
    assert mod("delivery").claim(timezone.now()).pk == fresh.pk
    assert mod("delivery").claim(timezone.now()).pk == failed.pk


def test_a_run_takes_no_new_row_after_a_minute(monkeypatch):
    """The heartbeat calls the job late after three minutes: up to a minute until the run starts,
    a minute of claiming and the last send stay under it. The next run goes on."""
    delivery = mod("delivery")
    clock = {"now": 100.0}
    tried: list[int] = []

    def attempt(row: Any) -> None:
        tried.append(1)
        clock["now"] += 25

    monkeypatch.setattr(delivery, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(delivery, "claim", lambda now: object())
    monkeypatch.setattr(delivery.recipients, "skip_reason", lambda row: "")
    monkeypatch.setattr(delivery, "attempt", attempt)
    monkeypatch.setattr(delivery, "settle", lambda row, result, now: None)
    assert delivery.send_due() == len(tried) == 3  # at 0, 25 and 50 seconds
    assert 60 + delivery.RUN_SECONDS + mail.MAX_TOTAL < 180


# ---- 2. the server's words --------------------------------------------------------------------


def test_a_server_that_echoes_the_sign_in_leaves_no_password_in_the_error():
    seen: list[bytes] = []

    def echo(conn: socket.socket, line: bytes) -> None:
        seen.append(line)
        conn.sendall(b"535 I do not like " + line.strip() + b"\r\n")

    with peer(smtp_answers({b"AUTH": echo})) as found:
        server = server_for(found)
        server.user = "ops"
        server.save()
        server.set_password(PASSWORD)
        sent = mail.deliver(server, "to@example.com", "s", "b")
    encoded = base64.b64encode(f"\0ops\0{PASSWORD}".encode()).decode()
    assert encoded.encode() in seen[0]  # the server did have it to echo
    assert not sent.ok and "535" in sent.error
    assert encoded not in sent.error and PASSWORD not in sent.error


def test_a_server_that_keeps_asking_with_the_sign_in_leaves_no_password_in_the_error():
    """smtplib gives up after a few rounds and quotes the server's last answer in its error."""

    def ask_again(conn: socket.socket, line: bytes) -> None:
        reader = conn.makefile("rb")
        echo = line.split()[-1]
        while line:
            conn.sendall(b"334 " + echo + b"\r\n")
            line = reader.readline()

    with peer(smtp_answers({b"AUTH": ask_again})) as found:
        server = server_for(found)
        server.user = "ops"
        server.save()
        server.set_password(PASSWORD)
        sent = mail.deliver(server, "to@example.com", "s", "b")
    encoded = base64.b64encode(f"\0ops\0{PASSWORD}".encode()).decode()
    assert not sent.ok and encoded not in sent.error
    assert sent.error == mail.SIGN_IN_REFUSED.format("")


def test_a_server_without_a_password_still_says_why_it_refused():
    def refuse(conn: socket.socket, line: bytes) -> None:
        conn.sendall(b"550 no such mailbox here\r\n")

    with peer(smtp_answers({b"RCPT": refuse})) as found:
        sent = mail.deliver(server_for(found), "to@example.com", "s", "b")
    assert not sent.ok and "no such mailbox" in sent.error


def test_a_refused_sender_address_stays_out_of_the_text_and_the_log(caplog):
    def refuse(conn: socket.socket, line: bytes) -> None:
        conn.sendall(b"550 <noreply-zz@example.org>: sender rejected\r\n")

    with peer(smtp_answers({b"MAIL": refuse})) as found:
        server = server_for(found)
        server.from_address = "noreply-zz@example.org"
        server.save()
        with caplog.at_level(logging.WARNING, logger=mail.__name__):
            sent = mail.deliver(server, "to@example.com", "s", "b")
    assert not sent.ok and "sender rejected" in sent.error
    assert "noreply-zz" not in sent.error and "noreply-zz" not in caplog.text


# ---- 3 and 5. the webhook ---------------------------------------------------------------------


def test_a_request_the_receiver_took_is_not_posted_to_the_next_address(tmp_path, monkeypatch):
    def take_and_stay_silent(conn: socket.socket, found: Peer) -> None:
        found.requests.append(conn.recv(65536))
        time.sleep(LIMIT + 1)

    webhook = mod("channels.webhook")
    with peer(take_and_stay_silent, tls=(tmp_path, monkeypatch)) as found:
        target = webhook.check_target(f"https://127.0.0.1:{found.port}/hook", allow_private=True)
        target = replace(target, addresses=("127.0.0.1", "127.0.0.1"))
        result = webhook._connect_and_post(target, {}, "{}", LIMIT)
    assert not result.ok and result.error == "Timed out."
    assert len(found.requests) == 1


def test_an_address_that_refuses_the_connection_is_followed_by_the_next(tmp_path, monkeypatch):
    def answer(conn: socket.socket, found: Peer) -> None:
        data = b""
        while not data.endswith(b"{}"):  # a close with unread bytes would reset the connection
            data += conn.recv(65536)
        conn.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")

    webhook = mod("channels.webhook")
    with peer(answer, tls=(tmp_path, monkeypatch)) as found:
        target = webhook.check_target(f"https://127.0.0.1:{found.port}/hook", allow_private=True)
        target = replace(target, addresses=("127.0.0.2", "127.0.0.1"))
        result = webhook._connect_and_post(target, {}, "{}", LIMIT)
    assert result.ok, result.error


def test_a_slow_name_lookup_counts_against_the_time_limit(monkeypatch):
    webhook = mod("channels.webhook")
    monkeypatch.setattr(webhook, "check_target", lambda *a, **k: time.sleep(LIMIT + 2))
    started = time.monotonic()
    result = webhook.post(webhook_channel("https://hook.example.com", timeout=LIMIT), {})
    assert not result.ok and result.error == "Timed out."
    assert time.monotonic() - started < LIMIT + 1


# ---- 6. a message the mail server took --------------------------------------------------------


def test_a_hang_up_after_the_message_was_handed_over_says_it_may_have_arrived():
    with peer(smtp_answers({b".": lambda conn, line: None})) as found:
        sent = mail.deliver(server_for(found), "to@example.com", "s", "b")
    assert len(found.messages) == 1
    assert not sent.ok and "may have been delivered" in sent.error


def test_a_slow_goodbye_does_not_undo_a_message_the_server_accepted(monkeypatch):
    monkeypatch.setattr(mail, "TOTAL_FACTOR", 1)

    def drip(conn: socket.socket, line: bytes) -> None:
        for _ in range(12):
            conn.sendall(b"221-bye\r\n")
            time.sleep(0.5)

    with peer(smtp_answers({b"QUIT": drip})) as found:
        sent = mail.deliver(server_for(found), "to@example.com", "s", "b")
    assert len(found.messages) == 1 and sent.ok
