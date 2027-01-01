"""The access CSV is the one truth for what a person can do in the browser
(decisions 0162, 0176 Q2).

A permission that has been granted must do something: whoever may create, change or delete a
model, or sees a button for it, can also read its list; and what a model's API offers equals what
its CSV rows grant.
"""

from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps
from django.conf import settings
from django.urls import get_resolver
from lxml import etree

from base.accounts import permission_files
from base.accounts.models import ADMINISTRATOR
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_user
from base.view_engine import access
from base.view_engine.model_api import ModelAPI
from base.view_engine.registry import VIEWSETS

WRITES = {"write", "create", "unlink"}


def served() -> dict[str, Any]:
    list(get_resolver().url_patterns)
    # a test add-on's viewset stays registered after its app is gone; it is not served then
    return {m: v for m, v in VIEWSETS.items() if m.split(".")[0] in apps.app_configs}


def covers(read: access.Row, other: access.Row) -> bool:
    """Everyone who passes `other` also passes `read` (administrators hold every permission)."""
    if read.permission == "":
        return True
    if other.permission == "":
        return False
    if other.permission == ADMINISTRATOR:
        return True  # only administrators pass `other`, and they pass any row
    if read.permission == ADMINISTRATOR or read.permission != other.permission:
        return False
    order = list(permission_files.catalogue().level_labels)
    return order.index(read.level) <= order.index(other.level)


def test_a_row_that_grants_a_change_is_matched_by_a_read_row_for_the_same_or_broader_people():
    served()
    missing = [
        f"{row.where} {row.id}"
        for model, rows in access.load().rows.items()
        if model.split(".")[0] in apps.app_configs
        for row in rows
        if row.flags & WRITES
        if not any("read" in other.flags and covers(other, row) for other in rows)
    ]
    assert not missing, missing


def stub(permission: str, level: str) -> Any:
    """A person who holds exactly one permission at one level."""
    order = list(permission_files.catalogue().level_labels)
    return SimpleNamespace(
        user_id=1,
        is_administrator=permission == ADMINISTRATOR,
        everywhere=permission == ADMINISTRATOR,
        holds=lambda name, wanted: name == permission and order.index(level) >= order.index(wanted),
    )


def buttons() -> list[tuple[str, str, str, str]]:
    found = []
    for module in settings.SHISO_MODULES:
        for path in (module.path).rglob("views/*.xml"):
            for record in etree.parse(path).iter("record"):
                model = next((f.text for f in record.iter("field") if f.get("name") == "model"), "")
                for button in record.iter("button", "smart_button"):
                    for group in (button.get("groups") or "").split(","):
                        who, _, level = group.strip().partition(":")
                        if who:
                            found.append((model, who, level, f"{path.name} {button.get('name')}"))
    return found


def test_whoever_sees_a_button_can_read_the_list_of_its_model():
    served()
    models = served()
    seen = [b for b in buttons() if access.canonical(b[0]) in {access.canonical(m) for m in models}]
    assert seen, "no button with groups found: the parser is wrong"
    refused = [
        f"{where}: {who}:{level} cannot read {model}"
        for model, who, level, where in seen
        if access.load().refusal(model, "read", stub(who, level or "all"))
    ]
    assert not refused, refused


def test_each_row_flag_is_offered_by_the_model_api_and_each_offer_has_a_row_flag():
    default = ModelAPI.__dataclass_fields__
    wrong = []
    for model, view in served().items():
        granted = {
            f for row in access.load().rows.get(access.canonical(model), ()) for f in row.flags
        }
        api = view.api
        for name, flag in (("create", "create"), ("edit", "write"), ("delete", "unlink")):
            offered = getattr(api, name) is not default[name].default or (
                flag in {a.operation for a in api.actions}  # an action is gated by its row
            )
            if offered != (flag in granted):
                wrong.append(f"{model} {flag}: api offers {offered}, csv grants {flag in granted}")
        for action in api.actions:
            if action.operation not in granted:
                wrong.append(f"{model} action {action.key} needs a {action.operation} row")
    assert not wrong, wrong


@pytest.mark.django_db
def test_a_person_who_may_only_add_servers_sees_the_servers_they_add(world):
    from base.accounts.models import Grant, PersonCapability, Role
    from fleet.tests.agents_helpers import make_host

    user = make_user("adder")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    PersonCapability.objects.create(user=user, capability="add_servers", level="all")
    host = make_host("h1")
    api = api_as(user)
    assert api.get("/api/v1/models/agents.host/").status_code == 200
    assert api.get(f"/api/v1/models/agents.host/{host.pk}").status_code == 200
