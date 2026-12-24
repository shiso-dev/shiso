"""M06-5b: Settings > Alerts is the engine's own lists and forms (decision 0170, section 16)."""

from importlib import import_module
from typing import Any

import pytest
from rest_framework.test import APIClient

from base.accounts.models import Grant  # noqa: F401
from base.tests.authority_helpers import grant, make_user
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.view_engine.declarations import Input
from base.view_engine.registry import declarations
from monitoring.tests.channel_helpers import (
    all_text_in_monitoring_tables_and_audit,
    fake_smtp,
    make_channel,
    mod,
)

pytestmark = pytest.mark.django_db
MODELS = (
    "monitoring.AlertRule",
    "monitoring.Channel",
    "monitoring.AlertRecipient",
    "monitoring.MaintenanceWindow",
    "monitoring.Delivery",
    "mail_server.MailServer",
)
MAIL = "/api/v1/models/mail_server.mailserver/"


def as_(user) -> APIClient:
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def admin():
    ensure_roles()
    return make_admin("screens-admin")


@pytest.mark.parametrize("name", MODELS)
def test_each_list_has_search_a_form_and_no_inline_input(name):  # (a)
    declared = declarations()[name]
    assert declared.list.search, name
    assert declared.form.children, name
    assert not [c for c in declared.list.children if isinstance(c, Input)], name


def test_a_channel_shows_the_label_of_its_kind_never_the_key(admin):  # (b)
    make_channel("webhook", "Hook", url="https://93.184.216.34/h", secrets={"signing_secret": "x"})
    row = as_(admin).get("/api/v1/models/monitoring.channel/").json()["results"]
    labels = {r["kind"]: r["kind_label"] for r in row}
    assert labels["in_app"] == "In app" and labels["webhook"] == "Signed webhook"
    channels = declarations()["monitoring.Channel"]
    assert "kind_label" in [getattr(c, "field", "") for c in channels.list.children]
    assert "kind" not in [getattr(c, "field", "") for c in channels.list.children]


def test_secrets_are_in_no_list_form_api_response_or_view(admin):  # (c)
    api = as_(admin)
    made = api.post(
        MAIL,
        {"name": "M", "host": "smtp.x.example.com", "port": 587, "security": "starttls",
         "from_address": "a@example.com", "password": "mail-secret-5b"},
        format="json",
    )  # fmt: skip
    hook = api.post(
        "/api/v1/models/monitoring.channel/",
        {"name": "H", "kind": "webhook", "url": "https://93.184.216.34/h",
         "signing_secret": "whsec_" + "QUJD" * 8},
        format="json",
    )  # fmt: skip
    assert made.status_code == hook.status_code == 201
    seen = b""
    for url in (MAIL, f"{MAIL}{made.json()['id']}", "/api/v1/models/monitoring.channel/",
                f"/api/v1/models/monitoring.channel/{hook.json()['id']}"):  # fmt: skip
        seen += api.get(url).content
    for name in MODELS:
        seen += api.get(f"/api/v1/views/{name}").content
    assert b"mail-secret-5b" not in seen and b"whsec_QUJD" not in seen
    assert "mail-secret-5b" not in all_text_in_monitoring_tables_and_audit()


@pytest.mark.parametrize("name", MODELS)
def test_a_person_who_is_not_an_administrator_gets_not_found(name):  # (d)
    ensure_roles()
    dev = make_user("screens-dev")
    grant(dev, "developer")
    api = as_(dev)
    assert api.get(f"/api/v1/views/{name}").status_code == 404
    assert api.get(f"/api/v1/models/{name.lower()}/").status_code in (403, 404)


def test_the_email_channel_sends_through_the_first_active_server_by_sequence(admin):  # (e)
    from base.mail_server.models import MailServer

    with fake_smtp() as low, fake_smtp() as off, fake_smtp() as high:

        def server(name: str, smtp: Any, seq: int, active: bool = True) -> None:
            row = MailServer.objects.create(
                name=name, host="127.0.0.1", port=smtp.port, security="none", user="u",
                from_address="s@example.com", sequence=seq, active=active,
            )  # fmt: skip
            row.set_password("pw")

        server("high", high, 20)
        server("off", off, 1, active=False)
        server("low", low, 10)
        channel = mod("models").Channel.objects.get(kind="email")
        recipient = type("R", (), {"address": "ops@example.com"})()
        result = (
            mod("channels.contract")
            .kinds()["email"]()
            .send(
                import_module("monitoring.tests.channel_helpers").make_message(),
                channel,
                recipient,
            )
        )
    assert result.ok, result.error
    assert (len(low.messages), len(off.messages), len(high.messages)) == (1, 0, 0)


def test_with_no_active_server_the_email_channel_says_so_without_raising():
    result = (
        mod("channels.contract")
        .kinds()["email"]()
        .send(
            import_module("monitoring.tests.channel_helpers").make_message(),
            mod("models").Channel.objects.get(kind="email"),
            type("R", (), {"address": "ops@example.com"})(),
        )
    )
    assert not result.ok and "mail server" in result.error.lower()
