"""A save sends only the fields a person changed, so every form's record takes one field alone, or
none: what was not sent stays as it is, and rules over several fields read it from the record."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.apps import apps
from django.urls import get_resolver
from django.utils import timezone

from base.accounts.models import Role
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.tests.authority_helpers import make_user, world  # noqa: F401
from base.tests.m02_world import ensure_roles
from base.view_engine import model_api
from monitoring.tests.channel_helpers import SPEC_SECRET
from source.tests.repository_helpers import (  # noqa: F401
    PRIVATE_IP,
    add,
    api_of,
    names,
    of,
)

pytestmark = pytest.mark.django_db
BASE = "/api/v1/models"


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def url(model: str, pk: Any = "") -> str:
    return f"{BASE}/{model}/{pk}"


def made(api: Any, model: str, **body: Any) -> Any:
    response = api.post(url(model), body, format="json")
    assert response.status_code == 201, response.content
    return response.json()["id"]


def patch(api: Any, model: str, pk: Any, body: dict[str, Any]) -> Any:
    return api.patch(url(model, pk), body, format="json")


def hook(api: Any, **more: Any) -> Any:
    body = {"name": "Hook", "kind": "webhook", "signing_secret": SPEC_SECRET}
    return made(api, "monitoring.channel", **body, url="https://93.184.216.34/h", **more)


# The record of every model whose form edits one, made as the screens make it.
RECORDS: dict[str, Callable[[Any, Any], Any]] = {
    "configuration.Setting": lambda api, two: Setting.objects.filter(section="")[0].pk,
    "accounts.Role": lambda api, two: Role.objects.get(key="developer").pk,
    "accounts.User": lambda api, two: make_user("somebody").pk,
    "mail_server.MailServer": lambda api, two: made(
        api,
        "mail_server.mailserver",
        name="SMTP",
        host="smtp.example.com",
        port=587,
        from_address="shiso@example.com",
    ),
    "vault.Secret": lambda api, two: made(api, "vault.secret", name="a.secret", value="x"),
    "tenancy.Client": lambda api, two: two.a1.client_id,
    "tenancy.Project": lambda api, two: two.a1.pk,
    "tenancy.Environment": lambda api, two: (
        apps.get_model("tenancy", "Environment").objects.filter(project=two.a1)[0].pk
    ),
    "agents.Host": lambda api, two: made(api, "agents.host", name="web-1"),
    "source.Repository": lambda api, two: add(api, two.a1).json()["id"],
    "monitoring.Channel": lambda api, two: hook(api, headers=[{"name": "X-A", "value": "a"}]),
    "monitoring.AlertRule": lambda api, two: (
        apps.get_model("monitoring", "AlertRule").objects.all()[0].pk
    ),
    "monitoring.MaintenanceWindow": lambda api, two: made(
        api,
        "monitoring.maintenancewindow",
        project=two.a1.pk,
        starts_at=timezone.now().isoformat(),
        ends_at=(timezone.now() + timedelta(hours=1)).isoformat(),
        reason="Work",
    ),
    "monitoring.AlertRecipient": lambda api, two: made(
        api, "monitoring.alertrecipient", address="a@example.com"
    ),
}
# A secret is only ever edited by giving its value again, before and after this change.
NEEDS_VALUE = {"vault.Secret"}
# Its form is for New only: every change of a service account is refused.
NEVER_EDITED = {"accounts.ServiceAccount"}


def inputs(node: dict[str, Any]) -> list[str]:
    own = [node["field"]] if node.get("input") and node["input"]["type"] != "password" else []
    return own + [name for child in node.get("children", []) for name in inputs(child)]


def form_fields(api: Any, model: str) -> list[str]:
    response = api.get(f"/api/v1/views/{model}")
    return inputs(response.json()["form"]) if response.status_code == 200 else []


def test_every_model_with_an_editable_form_is_covered() -> None:
    get_resolver().url_patterns  # noqa: B018  the routes register the viewsets
    api = api_of("boss")
    editable = {
        model
        for model, view in list(model_api.VIEWSETS.items())
        if "patch" in model_api._writes(view.api) and form_fields(api, model)
    }
    assert editable - {"sample_extension.Notebook"} == set(RECORDS) | NEVER_EDITED


def test_a_service_account_is_never_edited() -> None:
    api = api_of("boss")
    pk = made(api, "accounts.serviceaccount", name="ci", owner=make_user("somebody").pk)
    assert patch(api, "accounts.serviceaccount", pk, {"name": "other"}).status_code == 409


@pytest.mark.parametrize("model", sorted(set(RECORDS) - NEEDS_VALUE))
def test_each_field_of_a_form_saves_alone_and_so_does_nothing(
    model: str,
    world: Any,  # noqa: F811
) -> None:
    api = api_of("boss")
    pk, route = RECORDS[model](api, world), model.lower()
    before = api.get(url(route, pk)).json()
    for body in [{}, *({name: before.get(name)} for name in form_fields(api, model))]:
        response = patch(api, route, pk, body)
        assert response.status_code == 200, (body, response.content)
    after = api.get(url(route, pk)).json()
    changing = {"actions", "updated_at"}
    assert {k: v for k, v in after.items() if k not in changing} == {
        k: v for k, v in before.items() if k not in changing
    }


def test_two_people_change_two_permissions_of_a_role_and_both_stay() -> None:
    api = api_of("boss")
    pk = Role.objects.get(key="developer").pk
    role = api.get(url("accounts.role", pk)).json()
    first, second = [n for n in form_fields(api, "accounts.Role") if role.get(n)][:2]
    levels = {
        name: next(choice for choice in apps_levels(name) if choice != role[name])
        for name in (first, second)
    }
    for name, level in levels.items():
        assert patch(api, "accounts.role", pk, {name: level}).status_code == 200
    now = api.get(url("accounts.role", pk)).json()
    assert {name: now[name] for name in levels} == levels


def apps_levels(capability: str) -> list[str]:
    from base.accounts import level_sets

    return list(level_sets.LEVELS[capability])


def test_a_new_webhook_address_alone_keeps_asking_for_the_header_values() -> None:
    """The form sends the address and not the untouched header rows: the rows are not dropped."""
    api = api_of("boss")
    pk = hook(api, headers=[{"name": "X-A", "value": "a"}])
    moved = {"url": "https://93.184.216.35/h", "signing_secret": SPEC_SECRET}
    response = patch(api, "monitoring.channel", pk, moved)
    assert response.status_code == 400, response.content
    assert "Enter the value again" in str(response.json()["headers"])
    channel = apps.get_model("monitoring", "Channel").objects.get(pk=pk)
    assert (channel.url, channel.extra_headers()) == ("https://93.184.216.34/h", {"x-a": "a"})
    for rows in ([], [{"name": "x-a", "value": "new"}]):
        assert patch(api, "monitoring.channel", pk, {**moved, "headers": rows}).status_code == 200


def test_an_administrators_new_address_sent_with_the_tick_keeps_it(
    world: Any,  # noqa: F811
    names: dict[str, str],  # noqa: F811
) -> None:
    """The form sends the tick it shows with the changed address."""
    names["git.example.com"] = names["db.example.com"] = PRIVATE_IP
    boss = api_of("boss")
    pk = add(boss, world.a1, allow_internal=True).json()["id"]
    moved = {"address": "git@db.example.com:x.git", "allow_internal": True}
    response = boss.patch(of(pk), moved, format="json")
    assert response.status_code == 200, response.content
    assert response.json()["allow_internal"] is True


@pytest.mark.parametrize(
    ("made_of", "alone", "status"),
    [
        ("monitoring.AlertRecipient", {"address": ""}, 400),
        ("monitoring.AlertRecipient", {"address": "b@example.com"}, 200),
        ("monitoring.MaintenanceWindow", {"ends_at": "2000-01-01T00:00:00Z"}, 400),
        ("monitoring.MaintenanceWindow", {"reason": "Upgrade"}, 200),
        ("mail_server.MailServer", {"security": "ssl"}, 200),
        ("mail_server.MailServer", {"port": 465}, 200),
        ("tenancy.Client", {"contacts": [{"name": "A", "email": "a@example.com"}]}, 200),
        ("monitoring.Channel", {"allow_private": True}, 200),
        ("monitoring.Channel", {"name": "Other"}, 200),
    ],
)
def test_one_field_is_judged_with_the_rest_of_the_record(
    made_of: str,
    alone: dict[str, Any],
    status: int,
    world: Any,  # noqa: F811
) -> None:
    api = api_of("boss")
    pk = RECORDS[made_of](api, world)
    response = patch(api, made_of.lower(), pk, alone)
    assert response.status_code == status, response.content


def test_an_unchanged_server_leaves_no_audit_row() -> None:
    api = api_of("boss")
    pk = made(api, "agents.host", name="web-1")
    assert patch(api, "agents.host", pk, {}).status_code == 200
    assert not AuditEvent.objects.filter(action="host.updated").exists()
