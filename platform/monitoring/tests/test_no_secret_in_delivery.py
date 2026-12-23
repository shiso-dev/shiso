"""M06-5 (c) and the audit rule of point 8: the SMTP password, the webhook signing secrets and the
extra header values live in the vault only. A test searches every monitoring column, every audit
row, every API response, every delivery error and every log line for them."""

import logging
from typing import Any

import pytest
from rest_framework.test import APIClient

from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import (
    all_text_in_monitoring_tables_and_audit,
    email_channel,
    fake_smtp,
    make_channel,
    make_incident,
    make_world,
    mod,
    tls_hook,
    whsec,
)

pytestmark = pytest.mark.django_db

SMTP_PASSWORD = "smtp-pw-ZXCV-m065-marker"
SIGNING = whsec(b"signing-secret-marker-m065-24b")
NEXT_SIGNING = whsec(b"next-signing-marker-m065-24b!")
HEADER_VALUE = "Bearer header-token-marker-m065"
SECRETS = (SMTP_PASSWORD, SIGNING, NEXT_SIGNING, SIGNING[6:], HEADER_VALUE)


def hammer(tmp_path: Any, monkeypatch: Any, caplog: Any) -> Any:
    """Make every kind of failure that could echo a secret, and set every secret."""
    ensure_roles()
    admin = make_admin("secret-admin")
    _, _, env = make_world()
    with fake_smtp() as smtp, tls_hook(tmp_path, monkeypatch) as hook:
        smtp.reject_auth = True  # the server's refusal text repeats the password it was given
        hook.status, hook.reply = 500, (SIGNING + HEADER_VALUE).encode()
        email_channel(smtp.port, password=SMTP_PASSWORD, name="Mail")
        hooked = make_channel(
            "webhook",
            "Hook",
            url=hook.url + "/hook",
            allow_private=True,
            secrets={"signing_secret": SIGNING, "header_value_authorization": HEADER_VALUE},
        )
        hooked.set_secret("signing_secret_next", NEXT_SIGNING)
        hooked.set_secret("signing_secret", SIGNING)  # a replace
        with caplog.at_level(logging.DEBUG):
            mod("dispatch").dispatch(make_incident(env), "opened")
            mod("delivery").send_due()
    return admin


def test_no_secret_is_in_any_column_audit_row_or_delivery_error(tmp_path, monkeypatch, caplog):
    hammer(tmp_path, monkeypatch, caplog)
    text = all_text_in_monitoring_tables_and_audit()
    assert mod("models").Delivery.objects.exclude(last_error="").exists()  # the failures happened
    for secret in SECRETS:
        assert secret not in text, secret


def test_no_secret_is_in_any_log_line(tmp_path, monkeypatch, caplog):
    hammer(tmp_path, monkeypatch, caplog)
    logged = "\n".join(r.getMessage() + str(r.__dict__.get("exc_text", "")) for r in caplog.records)
    for secret in SECRETS:
        assert secret not in logged, secret


def test_no_secret_is_in_any_api_response(tmp_path, monkeypatch, caplog):
    admin = hammer(tmp_path, monkeypatch, caplog)
    api = APIClient()
    api.force_authenticate(admin)
    for route in ("monitoring.channel", "monitoring.delivery", "monitoring.alertrecipient"):
        response = api.get(f"/api/v1/models/{route}/")
        assert response.status_code == 200, route
        for secret in SECRETS:
            assert secret not in response.content.decode(), (route, secret)


def test_the_audit_records_that_a_password_was_set_but_not_its_value(tmp_path, monkeypatch, caplog):
    hammer(tmp_path, monkeypatch, caplog)
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert any("channel" in a and "created" in a for a in actions), actions
    assert any("secret" in a or "password" in a for a in actions), actions
