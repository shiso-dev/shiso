"""A secret, a tick or a recipient is saved with the address or scope it was given for: the form
sends the pair it showed, and a save judged on a record that changed meanwhile is refused."""

from collections.abc import Callable
from typing import Any

import pytest
from django.apps import apps

from base.audit.models import AuditEvent
from base.backup_storage.api import DestinationSerializer
from base.mail_server.api import MailServerSerializer
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.view_engine.inputs import input_schema
from monitoring.settings_api import ChannelSerializer
from monitoring.tests.channel_helpers import SPEC_SECRET
from source.tests.repository_helpers import PRIVATE_IP, add, api_of, names, of  # noqa: F401

pytestmark = pytest.mark.django_db
BASE = "/api/v1/models"
OLD, NEW = "https://93.184.216.34/h", "https://93.184.216.35/h"
URL_AND_TICK = ["url", "allow_private"]
PAIRS = {
    "source.repository": {"allow_internal": ["address"], "address": ["allow_internal"]},
    "mail_server.mailserver": {"password": ["host", "port", "security", "user"]},
    "monitoring.channel": {
        "signing_secret": URL_AND_TICK,
        "signing_secret_next": URL_AND_TICK,
        "headers": URL_AND_TICK,
        "allow_private": ["url"],
        "url": ["allow_private"],
    },
    "monitoring.alertrecipient": {
        "address": ["environment", "project"],
        "channel": ["environment", "project"],
        "environment": ["address", "channel", "project"],
        "project": ["address", "channel", "environment"],
    },
    "monitoring.maintenancewindow": {
        "starts_at": ["environment", "project"],
        "ends_at": ["environment", "project"],
    },
}


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def one(model: str, pk: Any) -> str:
    return f"{BASE}/{model}/{pk}"


def made(api: Any, model: str, **body: Any) -> Any:
    response = api.post(f"{BASE}/{model}/", body, format="json")
    assert response.status_code == 201, response.content
    return response.json()["id"]


def inputs(api: Any, model: str) -> dict[str, dict[str, Any]]:
    """The inputs of the model's form, as this person is served them."""

    def walk(node: dict[str, Any]) -> Any:
        if node.get("input"):
            yield node["field"], node["input"]
        for child in node.get("children", []):
            yield from walk(child)

    return dict(walk(api.get(f"/api/v1/views/{model}").json()["form"]))


def form_save(api: Any, model: str, shown: dict[str, Any], typed: dict[str, Any]) -> Any:
    """What the form sends: what was typed, with what goes along as the form showed it."""
    nodes = inputs(api, model)
    body = dict(typed)
    for name in typed:
        for other in nodes[name].get("judged_with", []):
            if other in nodes:
                body.setdefault(other, shown[other])
    return api.patch(one(model, shown["id"]), body, format="json")


def read(api: Any, model: str, pk: Any) -> dict[str, Any]:
    record: dict[str, Any] = api.get(one(model, pk)).json()
    return record


def row(label: str, pk: Any) -> Any:
    return apps.get_model(label).objects.get(pk=pk)


def hook(api: Any, **more: Any) -> Any:
    body = {"name": "Hook", "kind": "webhook", "signing_secret": SPEC_SECRET, "url": OLD}
    return made(api, "monitoring.channel", **{**body, **more})


def mail(api: Any, **more: Any) -> Any:
    """A mail server with a password, unless the password is given as None."""
    body = {"name": "SMTP", "host": "old.example.com", "port": 587, "password": "first", **more}
    given = {name: value for name, value in body.items() if value is not None}
    return made(api, "mail_server.mailserver", from_address="shiso@example.com", **given)


@pytest.mark.parametrize("model", sorted(PAIRS))
def test_the_form_is_told_which_fields_go_together(model: str) -> None:
    nodes = inputs(api_of("boss"), model)
    assert {n: i["judged_with"] for n, i in nodes.items() if "judged_with" in i} == PAIRS[model]
    assert {other for pair in PAIRS[model].values() for other in pair} <= set(nodes)


def test_a_backup_destinations_secret_key_and_tick_go_with_its_place() -> None:
    fields = DestinationSerializer().fields
    pairs = {
        name: input_schema(fields[name])["judged_with"]
        for name in DestinationSerializer.Meta.judged_with
    }
    assert pairs == {
        "secret_key": ["endpoint", "access_key_id", "allow_private"],
        "allow_private": ["endpoint"],
        "endpoint": ["allow_private"],
    }


def test_a_tick_is_saved_with_the_address_the_administrator_saw(
    world: Any,  # noqa: F811
    names: dict[str, str],  # noqa: F811
) -> None:
    boss, developer = api_of("boss"), api_of("dev", "developer", project=world.a1)
    pk = add(boss, world.a1).json()["id"]
    shown = read(boss, "source.repository", pk)
    moved = developer.patch(of(pk), {"address": "git@other.example.com:x.git"}, format="json")
    assert moved.status_code == 200, moved.content
    response = form_save(boss, "source.repository", shown, {"allow_internal": True})
    assert response.status_code == 200, response.content
    stored = row("source.Repository", pk)
    assert (stored.address, stored.allow_internal) == (shown["address"], True)


def test_a_mail_password_is_saved_with_the_host_it_was_typed_for() -> None:
    first, second = api_of("boss"), api_of("second")
    pk = mail(first)
    shown = read(first, "mail_server.mailserver", pk)
    moved = {"host": "other.example.com", "password": "theirs"}
    assert second.patch(one("mail_server.mailserver", pk), moved, format="json").status_code == 200
    response = form_save(first, "mail_server.mailserver", shown, {"password": "mine"})
    assert response.status_code == 200, response.content
    server = row("mail_server.MailServer", pk)
    assert (server.host, server.read_password()) == ("old.example.com", "mine")


def test_a_signing_secret_is_saved_with_the_address_it_was_typed_for() -> None:
    first, second = api_of("boss"), api_of("second")
    pk = hook(first)
    shown = read(first, "monitoring.channel", pk)
    moved = {"url": NEW, "signing_secret": SPEC_SECRET, "allow_private": True}
    assert second.patch(one("monitoring.channel", pk), moved, format="json").status_code == 200
    response = form_save(first, "monitoring.channel", shown, {"signing_secret": SPEC_SECRET})
    assert response.status_code == 200, response.content
    channel = row("monitoring.Channel", pk)
    assert (channel.url, channel.allow_private) == (OLD, False)


def test_a_header_value_is_never_stored_for_an_address_the_form_did_not_show() -> None:
    first, second = api_of("boss"), api_of("second")
    pk = hook(first, headers=[{"name": "x-a", "value": "a"}])
    shown = read(first, "monitoring.channel", pk)
    theirs = [{"name": "x-a", "value": "theirs"}]
    moved = {"url": NEW, "signing_secret": SPEC_SECRET, "headers": theirs}
    assert second.patch(one("monitoring.channel", pk), moved, format="json").status_code == 200
    typed = {"headers": [{"name": "x-a", "value": "mine"}]}
    response = form_save(first, "monitoring.channel", shown, typed)
    assert response.status_code == 400, response.content  # the old address wants its secret again
    channel = row("monitoring.Channel", pk)
    assert (channel.url, channel.extra_headers()) == (NEW, {"x-a": "theirs"})


def test_a_new_recipient_keeps_the_scope_the_form_showed(world: Any) -> None:  # noqa: F811
    first, second = api_of("boss"), api_of("second")
    pk = made(first, "monitoring.alertrecipient", address="a@example.com", project=world.a1.pk)
    shown = read(first, "monitoring.alertrecipient", pk)
    wide = second.patch(one("monitoring.alertrecipient", pk), {"project": None}, format="json")
    assert wide.status_code == 200, wide.content
    typed = {"address": "b@example.com"}
    response = form_save(first, "monitoring.alertrecipient", shown, typed)
    assert response.status_code == 200, response.content
    recipient = row("monitoring.AlertRecipient", pk)
    assert (recipient.address, recipient.project_id) == ("b@example.com", world.a1.pk)


def test_a_new_scope_goes_to_the_address_the_form_showed(world: Any) -> None:  # noqa: F811
    first, second = api_of("boss"), api_of("second")
    pk = made(first, "monitoring.alertrecipient", address="a@example.com", project=world.a1.pk)
    shown = read(first, "monitoring.alertrecipient", pk)
    other = second.patch(
        one("monitoring.alertrecipient", pk), {"address": "b@example.com"}, format="json"
    )
    assert other.status_code == 200, other.content
    response = form_save(first, "monitoring.alertrecipient", shown, {"project": None})
    assert response.status_code == 200, response.content
    recipient = row("monitoring.AlertRecipient", pk)
    assert (recipient.address, recipient.project_id) == ("a@example.com", None)


def test_a_field_sent_along_unchanged_is_not_named_in_the_history() -> None:
    api = api_of("boss")
    pk = hook(api)
    shown = read(api, "monitoring.channel", pk)
    typed = {"signing_secret": SPEC_SECRET}
    assert form_save(api, "monitoring.channel", shown, typed).status_code == 200
    event = AuditEvent.objects.get(action="monitoring.channel_changed")
    assert event.detail["fields"] == "signing_secret"


def test_an_administrators_new_address_without_the_tick_loses_it(
    world: Any,  # noqa: F811
    names: dict[str, str],  # noqa: F811
) -> None:
    boss = api_of("boss")
    pk = add(boss, world.a1, allow_internal=True).json()["id"]
    response = boss.patch(of(pk), {"address": "git@other.example.com:x.git"}, format="json")
    assert response.status_code == 200, response.content
    assert response.json()["allow_internal"] is False


@pytest.mark.parametrize(("ip", "status"), [("93.184.216.36", 200), (PRIVATE_IP, 400)])
def test_a_developers_form_moves_a_ticked_repository_as_before(
    ip: str,
    status: int,
    world: Any,  # noqa: F811
    names: dict[str, str],  # noqa: F811
) -> None:
    """The tick is no input of a developer's form, so nothing goes along with the address."""
    names["git.example.com"] = PRIVATE_IP
    names["other.example.com"] = ip
    boss, developer = api_of("boss"), api_of("dev", "developer", project=world.a1)
    pk = add(boss, world.a1, allow_internal=True).json()["id"]
    assert "allow_internal" not in inputs(developer, "source.repository")
    shown = read(developer, "source.repository", pk)
    typed = {"address": "git@other.example.com:x.git"}
    response = form_save(developer, "source.repository", shown, typed)
    assert response.status_code == status, response.content
    assert row("source.Repository", pk).allow_internal is (status != 200)


def meanwhile(monkeypatch: pytest.MonkeyPatch, serializer: type, change: Callable[[], Any]) -> None:
    """Another save lands between this one's check and its write."""
    judge = serializer.validate  # type: ignore[attr-defined]

    def validate(self: Any, attrs: dict[str, Any]) -> dict[str, Any]:
        judged: dict[str, Any] = judge(self, attrs)
        change()
        return judged

    monkeypatch.setattr(serializer, "validate", validate)


@pytest.mark.parametrize(
    ("sent", "theirs"),
    [
        ({"timeout": 5}, "url"),
        ({"name": "Other"}, "allow_private"),
        ({"url": NEW, "signing_secret": SPEC_SECRET}, "header"),
        ({"url": NEW, "signing_secret": SPEC_SECRET}, "next secret"),
    ],
)
def test_a_channel_changed_during_the_save_answers_409(
    sent: dict[str, Any], theirs: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = api_of("boss")
    pk = hook(api)
    channels = apps.get_model("monitoring", "Channel").objects
    actor = make_admin("other")
    change: dict[str, Callable[[], Any]] = {
        "url": lambda: channels.filter(pk=pk).update(url=NEW),
        "allow_private": lambda: channels.filter(pk=pk).update(allow_private=True),
        "header": lambda: channels.get(pk=pk).set_secret("header_value_x-b", "b", actor),
        "next secret": lambda: channels.get(pk=pk).set_secret(
            "signing_secret_next", SPEC_SECRET, actor
        ),
    }
    meanwhile(monkeypatch, ChannelSerializer, change[theirs])
    response = api.patch(one("monitoring.channel", pk), sent, format="json")
    assert response.status_code == 409, response.content


def test_a_channel_keeps_what_another_save_wrote_during_this_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = api_of("boss")
    pk = hook(api)
    channels = apps.get_model("monitoring", "Channel").objects
    meanwhile(monkeypatch, ChannelSerializer, lambda: channels.filter(pk=pk).update(name="Theirs"))
    response = api.patch(one("monitoring.channel", pk), {"timeout": 5}, format="json")
    assert response.status_code == 200, response.content
    channel = channels.get(pk=pk)
    assert (channel.name, channel.timeout) == ("Theirs", 5)


@pytest.mark.parametrize(
    ("made_with", "sent", "theirs"),
    [
        ({}, {"timeout": 5}, "host"),
        ({"password": None}, {"host": "new.example.com"}, "password"),
        ({"password": None}, {"security": "none"}, "password"),
        ({"host": "localhost", "password": None}, {"password": "mine"}, "security"),
    ],
)
def test_a_mail_server_changed_during_the_save_answers_409(
    made_with: dict[str, Any],
    sent: dict[str, Any],
    theirs: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = api_of("boss")
    pk = mail(api, **made_with)
    servers = apps.get_model("mail_server", "MailServer").objects
    actor = make_admin("other")
    change: dict[str, Callable[[], Any]] = {
        "host": lambda: servers.filter(pk=pk).update(host="other.example.com"),
        "security": lambda: servers.filter(pk=pk).update(security="none"),
        "password": lambda: servers.get(pk=pk).set_password("theirs", actor),
    }
    meanwhile(monkeypatch, MailServerSerializer, change[theirs])
    response = api.patch(one("mail_server.mailserver", pk), sent, format="json")
    assert response.status_code == 409, response.content
