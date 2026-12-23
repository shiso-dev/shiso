"""M06-5b: Outgoing mail servers (Odoo's `ir.mail_server`) are one model in base. The password is
write-only and lives in the vault; plain SMTP with a password is refused except on this machine; a
new host needs the password again; the timeout is capped; errors are scrubbed; the test email
goes to the signed-in person only."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import closed_port, fake_smtp

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/mail_server.mailserver/"
PASSWORD = "mail-pw-m065b"


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("mail-admin"))
    return client


def body(**extra: Any) -> dict[str, Any]:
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


def test_the_password_is_write_only_and_a_flag_says_it_is_set(api):
    made = api.post(URL, body(), format="json")
    assert made.status_code == 201, made.content
    for text in (made.content, api.get(URL).content, api.get(f"{URL}{made.json()['id']}").content):
        assert PASSWORD.encode() not in text
    assert made.json()["has_password"] is True and "password" not in made.json()


def test_plain_smtp_with_a_password_to_another_host_is_refused_but_this_machine_may(api):
    assert api.post(URL, body(security="none"), format="json").status_code == 400
    assert api.post(URL, body(security="none", host="127.0.0.1"), format="json").status_code == 201


def test_a_new_host_needs_the_password_again(api):
    pk = api.post(URL, body(), format="json").json()["id"]
    other = {"host": "smtp.other.example.com"}
    assert api.patch(f"{URL}{pk}", other, format="json").status_code == 400
    assert api.patch(f"{URL}{pk}", {**other, "password": "new"}, format="json").status_code == 200


def test_the_timeout_has_an_upper_limit(api):
    assert api.post(URL, body(timeout=31), format="json").status_code == 400
    assert api.post(URL, body(timeout=30), format="json").status_code == 201


def test_send_test_email_goes_to_the_signed_in_person_and_is_audited(api):
    with fake_smtp() as smtp:
        pk = api.post(
            URL, body(host="127.0.0.1", port=smtp.port, security="none"), format="json"
        ).json()["id"]
        result = api.post(f"{URL}{pk}/actions/send_test", {}, format="json")
    assert result.status_code == 200, result.content
    assert result.json()["ok"] is True
    assert [m["to"] for m in smtp.messages] == [[result.json()["to"]]]
    assert smtp.logins == [("mailer", PASSWORD)]
    assert AuditEvent.objects.filter(action="mailserver.test_email_sent").exists()


def test_a_failed_test_shows_a_scrubbed_error_without_the_password(api):
    pk = api.post(
        URL, body(host="127.0.0.1", port=closed_port(), security="none"), format="json"
    ).json()["id"]
    result = api.post(f"{URL}{pk}/actions/send_test", {}, format="json")
    assert result.status_code == 200 and result.json()["ok"] is False
    assert PASSWORD not in result.content.decode()


def test_the_secret_is_in_no_audit_row_and_no_table(api):
    api.post(URL, body(), format="json")
    from monitoring.tests.channel_helpers import all_text_in_monitoring_tables_and_audit

    assert PASSWORD not in all_text_in_monitoring_tables_and_audit()


def test_the_test_email_result_is_scrubbed(api, monkeypatch):
    from base.mail_server import services

    pk = api.post(URL, body(), format="json").json()["id"]
    monkeypatch.setattr(
        services,
        "send_test",
        lambda server, to: services.Sent(ok=False, error="boom Bearer abc.def-ghi"),
    )
    response = api.post(f"{URL}{pk}/actions/send_test", {}, format="json")
    assert "boom" in response.content.decode() and "abc.def-ghi" not in response.content.decode()


def test_the_list_filters_and_groups_by_security(api):
    for name, security in (("One", "starttls"), ("Two", "ssl"), ("Three", "ssl")):
        assert api.post(URL, body(name=name, security=security), format="json").status_code == 201
    listed = api.get(URL, {"security": "ssl"}).json()["results"]
    assert {row["name"] for row in listed} == {"Two", "Three"}
    groups = api.get(URL, {"group_by": "security"}).json()["groups"]
    assert {(row["label"], row["count"]) for row in groups} == {("STARTTLS", 1), ("SSL", 2)}
