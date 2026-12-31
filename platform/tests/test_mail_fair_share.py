"""The queue takes turns between addresses and between alerts and other email, and hands a whole
email to the server: HTML, files and an envelope sender."""

import email
from email.policy import default as email_policy
from typing import Any

import pytest

from base.mail_server import services
from monitoring.tests.channel_helpers import fake_smtp
from tests.test_mail_queue import (
    PASSWORD,
    Source,
    add,
    mail_server,
    mails,
    queue,
    sent,
    source,
)

__all__ = ["sent", "source"]


def order(sent: list[dict[str, Any]]) -> list[str]:
    return [call["to"].partition("@")[0] for call in sent]


@pytest.mark.django_db
def test_many_emails_to_one_address_do_not_hold_up_the_others(source: Source, sent):
    mail_server(25)
    for i in range(4):
        add("slow@example.com", source_id=i)
    add("b@example.com", source_id=10)
    add("c@example.com", source_id=11)
    queue().send_due()
    assert order(sent) == ["slow", "b", "c", "slow", "slow", "slow"]


@pytest.mark.django_db
def test_a_flood_of_alerts_lets_other_email_through(source: Source, sent):
    mail_server(25)
    for i in range(12):
        add(f"alert{i}@example.com", source_id=i, priority=queue().ALERT)
    add("person@example.com", source_id=99)
    queue().send_due()
    assert order(sent).index("person") == queue().ALERT_TURNS
    assert order(sent)[0] == "alert0"  # alerts still go first


@pytest.mark.django_db
def test_html_files_and_an_envelope_sender_reach_the_server(source: Source):
    source.content = {
        "subject": "s",
        "text": "plain words",
        "html": "<p>rich words</p>",
        "envelope": "bounce+1.x@mail.example.com",
        "files": [queue().File("a\r\nb.txt", b"abc", "application/octet-stream")],
    }
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        add()
        queue().send_due()
    (row,) = smtp.messages
    got = email.message_from_string(row["data"], policy=email_policy)
    assert row["from"] == "bounce+1.x@mail.example.com" and got["From"] == "shiso@example.com"
    assert got.get_body(("plain",)).get_content().strip() == "plain words"
    assert "rich words" in got.get_body(("html",)).get_content()
    (file,) = got.iter_attachments()
    assert file.get_filename() == "a b.txt" and file.get_payload(decode=True) == b"abc"


@pytest.mark.django_db
def test_a_large_email_arrives_whole(source: Source):
    content = bytes(range(256)) * 20_000  # 5 MB
    source.content = {
        "subject": "s",
        "text": "t",
        "files": [queue().File("big.bin", content, "application/octet-stream")],
    }
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        add()
        queue().send_due()
    got = email.message_from_string(smtp.messages[0]["data"], policy=email_policy)
    assert next(got.iter_attachments()).get_payload(decode=True) == content
    assert mails().get().state == "sent"


@pytest.mark.django_db
def test_signed_addresses_and_secrets_stay_out_of_the_stored_error(source: Source, monkeypatch):
    signed = "bounce+1.abcdefghij@mail.example.com"
    source.content = {
        "subject": "s",
        "text": "t",
        "envelope": signed,
        "headers": {"Reply-To": "reply+m1.2.3.secretsig@mail.example.com"},
    }
    said = f"550 no {signed} reply+m1.2.3.secretsig@mail.example.com password=hunter2"

    class Refused(Exception):
        smtp_code = 550
        smtp_error = said.encode()

    monkeypatch.setattr(
        services.EmailMultiAlternatives,
        "send",
        lambda self, *a, **k: (_ for _ in ()).throw(Refused()),
    )
    mail_server(25, "")
    add()
    queue().send_due()
    error = mails().get().last_error
    assert "550" in error and PASSWORD not in error
    for hidden in ("abcdefghij", "secretsig", "hunter2"):
        assert hidden not in error
