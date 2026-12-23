"""M06-5 (j), decision 0170 point 4 and Q14: SMTP through Django's backend, password only in the
vault; a "send test email" goes to the signed-in person only; a blocked port records an error, is
retried, and never fails the incident or an operation."""

from typing import Any

import pytest

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import (
    closed_port,
    email_channel,
    fake_smtp,
    make_incident,
    make_message,
    make_world,
    mod,
)

pytestmark = pytest.mark.django_db


def send(channel: Any, address: str = "ops@example.com", **message: Any) -> Any:
    class Recipient:
        pass

    recipient = Recipient()
    recipient.address = address  # type: ignore[attr-defined]
    return (
        mod("channels.contract")
        .kinds()["email"]()
        .send(make_message(**message), channel, recipient)
    )


def test_the_mail_is_plain_text_with_a_link_and_a_subject_naming_severity_event_and_environment():
    with fake_smtp() as smtp:
        result = send(email_channel(smtp.port))
    assert result.ok
    (mail,) = smtp.messages
    assert mail["to"] == ["ops@example.com"] and mail["from"] == "shiso@example.com"
    data = mail["data"]
    subject = next(line for line in data.splitlines() if line.lower().startswith("subject:"))
    assert "critical" in subject.lower() and "Acme ERP / Production" in subject
    assert "health" in subject.lower()  # the event type, in words or as its key
    assert "text/html" not in data.lower()
    assert "https://shiso.example/incidents/42" in data


def test_the_password_is_read_from_the_vault_inside_the_send():
    with fake_smtp() as smtp:
        send(email_channel(smtp.port, password="vault-held-password"))
    assert smtp.logins == [("mailer", "vault-held-password")]


def test_a_blocked_port_is_an_error_result_not_an_exception():
    result = send(email_channel(closed_port()))
    assert not result.ok and result.error


def test_a_bad_login_is_an_error_result_without_the_password():
    with fake_smtp() as smtp:
        smtp.reject_auth = True
        result = send(email_channel(smtp.port, password="rejected-password-m065"))
    assert not result.ok and result.error
    assert "rejected-password-m065" not in result.error
    assert smtp.messages == []


def test_a_blocked_smtp_port_records_an_error_and_does_not_fail_the_incident_or_the_evaluator():
    ensure_roles()
    make_admin("mail-down-admin")
    _, _, env = make_world()
    channel = email_channel(closed_port(), name="Down")
    incident = make_incident(env)
    mod("dispatch").dispatch(incident, "opened")
    mod("delivery").send_due()  # must not raise
    incident.refresh_from_db()
    assert incident.state == "open"
    deliveries = mod("models").Delivery.objects.filter(channel=channel)
    assert deliveries.exists()
    delivery = deliveries.first()
    assert delivery.state in ("queued", "failed") and delivery.attempts == 1 and delivery.last_error
