"""Packet `alertmail`: the email channel is there by itself, an email without a mail server is
not a failure, and a message about a server names the server to those who are told already."""

from typing import Any

import pytest

from base.accounts.models import ExternalId, Grant, Role, User
from base.audit.models import AuditEvent
from base.mail_server.models import MailServer
from base.mail_server.services import NO_SERVER
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.m02_world import ensure_roles
from base.view_engine.data_files import load_data
from fleet.tests.agents_helpers import make_host
from monitoring.tests.channel_helpers import (
    closed_port,
    fake_smtp,
    make_channel,
    make_incident,
    make_world,
    mod,
    model,
    parse,
    tls_hook,
    webhook_channel,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin() -> User:
    ensure_roles()
    return make_admin("mail-admin")


def emails() -> Any:
    return model("Channel").objects.filter(kind="email")


def without_email_channel() -> None:
    """A SHISO from before this packet: no email channel and no external ID for one."""
    emails().delete()
    ExternalId.objects.filter(name="monitoring_channel_email").delete()


def mail_server(port: int) -> None:
    MailServer.objects.create(
        name="Out", host="127.0.0.1", port=port, security="none", from_address="s@example.com"
    )


def server_incident(name: str = "web-03") -> Any:
    host = make_host(name, enrolled=True)
    rule = model("AlertRule").objects.get(event_type="agent_offline")
    return make_incident(None, host=host, rule=rule)  # type: ignore[arg-type]


def tell(incident: Any) -> None:
    mod("dispatch").dispatch(incident, "opened")
    mod("delivery").send_due()


def email_rows() -> Any:
    return model("Delivery").objects.filter(channel__kind="email")


# 1, 2, 4: the two channels


def test_a_new_shiso_has_an_in_app_and_an_email_channel():
    found = model("Channel").objects.values_list("name", "kind", "active")
    assert set(found) == {("In app", "in_app", True), ("Email", "email", True)}


def test_an_update_adds_the_email_channel_where_there_is_none():
    without_email_channel()
    load_data()
    assert [(c.name, c.active) for c in emails()] == [("Email", True)]


@pytest.mark.parametrize("active", [True, False])
def test_an_update_adds_no_second_email_channel(active):
    without_email_channel()
    own = model("Channel").objects.create(name="Team mail", kind="email", active=active)
    load_data()
    load_data()
    assert [(c.pk, c.name, c.active) for c in emails()] == [(own.pk, "Team mail", active)]


def test_an_update_does_not_fail_where_another_channel_holds_the_name():
    without_email_channel()
    model("Channel").objects.create(name="Email", kind="webhook", url="https://x.example")
    load_data()
    assert not emails()


def test_an_update_leaves_an_archived_and_renamed_email_channel_alone():
    emails().update(name="Mail to staff", active=False)
    load_data()
    assert [(c.name, c.active) for c in emails()] == [("Mail to staff", False)]


# 3: no mail server


def test_without_a_mail_server_an_email_is_skipped_and_the_next_alert_goes_out(admin):
    incident = server_incident()
    tell(incident)
    (row,) = email_rows()
    assert (row.state, row.last_error, row.next_attempt_at) == ("skipped", NO_SERVER, None)
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        tell(incident)
    assert [m["to"] for m in smtp.messages] == [[admin.email]]


def test_a_person_without_an_address_is_skipped_and_not_tried_again(admin):
    User.objects.filter(pk=admin.pk).update(email="")
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        tell(server_incident())
    (row,) = email_rows()
    assert (row.state, row.next_attempt_at) == ("skipped", None)
    assert row.last_error == "This person has no email address."
    assert smtp.messages == []


@pytest.mark.parametrize("reason", ["no token: password=hunter2 Bearer abc.def", "x" * 301])
def test_a_reason_to_skip_is_cleaned_and_cut_like_an_error(admin, reason):
    contract = mod("channels.contract")

    class Chat(contract.ChannelKind):  # type: ignore[name-defined, misc]
        key = "sample_chat"
        contract = 1

        def send(self, message: Any, channel: Any, recipient: Any) -> Any:
            return mod("channels.contract").SendResult(ok=False, error=reason, skipped=True)

    contract.register(Chat)
    try:
        make_channel("sample_chat", "Chat")
        tell(server_incident())
    finally:
        contract.unregister("sample_chat")
    row = model("Delivery").objects.get(channel__kind="sample_chat")
    assert row.state == "skipped" and 0 < len(row.last_error) <= 300
    assert "hunter2" not in row.last_error and "abc.def" not in row.last_error


def test_a_skipped_message_does_not_hide_that_all_others_fail(admin):
    mail_server(closed_port())
    incident = server_incident()
    for kind in ("opened", "reminder", "recovered"):
        mod("dispatch").dispatch(incident, kind)
    mod("delivery").send_due()
    channel = emails().get()
    url = f"/api/v1/models/monitoring.channel/{channel.pk}"
    assert api_as(admin).get(url).json()["needs_attention"] is True
    User.objects.filter(pk=admin.pk).update(email="")
    tell(incident)
    assert email_rows().filter(state="skipped").count() == 1
    assert api_as(admin).get(url).json()["needs_attention"] is True


# 5, 6: the server is named


def test_the_email_about_a_server_names_it(admin):
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        tell(server_incident())
    (mail,) = smtp.messages
    assert "Subject: SHISO critical: agent offline on web-03" in mail["data"]
    assert "Server: web-03" in mail["data"]


def test_an_alert_about_shiso_itself_still_says_the_platform(admin):
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        tell(make_incident(None))  # type: ignore[arg-type]
    assert "on the platform" in smtp.messages[0]["data"]


def test_a_server_name_with_a_line_break_stays_one_line(admin):
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        tell(server_incident("web\r\nBcc: x@example.com"))
    (mail,) = smtp.messages
    assert mail["to"] == [admin.email]
    assert "Server: web Bcc: x@example.com" in mail["data"]


@pytest.mark.parametrize("hidden", ["\x1b", "\x7f", "\u202e", "\u200b"])
def test_a_server_name_shows_all_its_characters(admin, hidden):
    message = mod("delivery").message_for
    tell(server_incident(f"web{hidden}-03"))
    assert message(email_rows().get()).server == "web-03"


def test_a_project_name_with_a_line_break_cannot_add_a_line(admin):
    _, _, env = make_world()
    Project.objects.filter(pk=env.project_id).update(name="Acme\nServer: web-01")
    tell(make_incident(env))
    row = email_rows().first()
    assert mod("delivery").message_for(row).project == "Acme Server: web-01"


def test_the_webhook_has_a_server_field_beside_the_others(admin, tmp_path, monkeypatch):
    with tls_hook(tmp_path, monkeypatch) as hook:
        model("AlertRecipient").objects.create(channel=webhook_channel(hook.url))
        tell(server_incident())
    body = parse(hook.requests[0]["body"])
    assert body["server"] == "web-03"
    assert body["environment"] == body["project"] == ""
    assert set(body) == {
        "incident_id", "state", "severity", "kind", "event_type", "environment", "project",
        "server", "link",
    }  # fmt: skip


# 7: nobody hears about a server who did not before


def other_client() -> tuple[Project, Environment]:
    client = Client.objects.create(name="Other", slug="am-other")
    project = Project.objects.create(name="Other ERP", client=client)
    env = Environment.objects.create(
        project=project, client=client, name="Other ERP / Production", kind="production"
    )
    return project, env


def test_a_person_of_another_client_hears_nothing_of_the_server_or_the_client(admin):
    _, _, env = make_world()
    _, theirs = other_client()
    outsider = make_user("am-outsider")
    Grant.objects.create(
        user=outsider, role=Role.objects.get(key="functional_consultant"), client=theirs.client
    )
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        tell(server_incident())
        tell(make_incident(env))
    assert [m["to"] for m in smtp.messages] == [[admin.email], [admin.email]]


def test_a_webhook_of_one_project_hears_nothing_of_a_server(admin, tmp_path, monkeypatch):
    project, env = other_client()
    with tls_hook(tmp_path, monkeypatch) as hook:
        model("AlertRecipient").objects.create(channel=webhook_channel(hook.url), project=project)
        tell(server_incident())
        assert hook.requests == []
        # an environment's incident carries no server, even one that names a host
        tell(make_incident(env, host=make_host("db-07", enrolled=True)))
    (request,) = hook.requests
    assert parse(request["body"])["server"] == ""
    assert "db-07" not in request["body"]


# from the security review of `permtable`: behaviour that was there with nothing holding it


@pytest.mark.parametrize("name", ["monitoring.channel", "mail_server.mailserver"])
def test_active_is_not_edited_and_archive_and_unarchive_are_audited(admin, name):
    if name == "monitoring.channel":
        row = model("Channel").objects.get(kind="email")
    else:
        row = MailServer.objects.create(name="Out", host="smtp.example.com")
    api, url = api_as(admin), f"/api/v1/models/{name}/{row.pk}"
    assert api.patch(url, {"active": False}, format="json").status_code == 400
    row.refresh_from_db()
    assert row.active

    def actions() -> list[str]:
        mine = AuditEvent.objects.filter(target_id=str(row.pk), action__endswith="activated")
        return [e.action.replace(".", "_").rsplit("_", 1)[1] for e in mine.order_by("id")]

    assert api.post(f"{url}/actions/archive").status_code == 200
    assert api.post(f"{url}/actions/unarchive").status_code == 200
    assert actions() == ["deactivated", "reactivated"]
