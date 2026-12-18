"""The view switcher (decision 0172, points 1 and 2): an action's `view_mode` lists the views a
screen offers, the first is the default, a person's choice is kept per action, and the card
views exist beside the lists."""

import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from lxml import etree

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.test_xml_views import Module, base_module

PLATFORM = Path(__file__).resolve().parents[2]
CARD_MODELS = {
    "tenancy.Client": "Clients",
    "tenancy.Environment": "Environments",
    "accounts.User": "People",
    "accounts.Role": "Roles",
    "modules.Module": "Modules",
    "operations.Operation": "Operations",
    "discovery.Resource": "Discovery resources",
}
# A model's own window action: the one act_window of that model with no `key` field.


def windows() -> dict[str, list[str]]:
    """model -> its `view_mode` list, read from every shipped view file."""
    found: dict[str, list[str]] = {}
    for path in PLATFORM.glob("**/views/*.xml"):
        if "tests" in path.relative_to(PLATFORM).parts:
            continue
        for record in etree.parse(str(path)).iterfind(".//record[@model='ir.actions.act_window']"):
            fields = {f.get("name"): (f.text or "").strip() for f in record.iterfind("field")}
            if "key" not in fields and "view_mode" in fields:
                found[fields["res_model"]] = [m.strip() for m in fields["view_mode"].split(",")]
    return found


def views_of(api: Any, model: str) -> dict[str, Any]:
    response = api.get(f"/api/v1/views/{model}")
    assert response.status_code == 200, model
    result: dict[str, Any] = response.json()
    return result


# 1. view_mode decides the views offered, and their order ----------------------------------------


@pytest.mark.django_db
def test_the_views_endpoint_sends_each_actions_view_mode_in_order(world):
    api = api_as(make_admin("switch-admin"))
    mode = windows()
    assert len(mode) >= 10
    for model, expected in mode.items():
        assert views_of(api, model)["view_mode"] == expected, model


@pytest.mark.django_db
def test_the_menu_action_lists_views_in_view_mode_order(world):
    tree = api_as(make_admin("switch-menu")).get("/api/v1/navigation?version=2").json()
    mode = windows()
    seen = 0
    for app in tree["apps"]:
        for item in app["items"]:
            if item["action"]["type"] == "window":
                assert item["action"]["views"] == mode[item["action"]["model"]], item["route"]
                seen += 1
    assert seen >= 6


# 4. Projects and Servers keep their card default and also offer the list ------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("model", ["tenancy.Project", "agents.Host"])
def test_projects_and_servers_offer_cards_and_list_with_cards_first(world, model):
    modes = views_of(api_as(make_admin("switch-first")), model)["view_mode"]
    assert modes[:2] == ["card", "list"]
    assert "card" in windows()[model][:1]


# 6. Card views for the seven models --------------------------------------------------------------

# model -> (hints every card must name, among title, secondary, statuses, time)
CARD_HINTS = {
    "tenancy.Client": ("title", "secondary"),
    "tenancy.Environment": ("title", "secondary"),
    "accounts.User": ("title", "secondary", "statuses"),
    "accounts.Role": ("title",),
    "modules.Module": ("title", "secondary", "statuses"),
    "operations.Operation": ("title", "statuses", "time"),
    "discovery.Resource": ("title", "secondary", "statuses"),
}


@pytest.mark.django_db
@pytest.mark.parametrize("model", CARD_MODELS)
def test_these_seven_models_offer_card_and_list(world, model):
    body = views_of(api_as(make_admin("switch-seven")), model)
    assert {"card", "list"} <= set(body["view_mode"]), model
    assert set(windows()[model]) >= {"card", "list"}, model
    card = body["card"]
    for hint in CARD_HINTS[model]:
        assert card[hint], f"{model} card has no {hint}"
    shown = {node["field"] for node in body["list"]["children"]}
    assert {card[h] for h in ("title", "secondary", "statuses", "time") if card.get(h)} <= shown


# 3. The choice is kept per action and per person ------------------------------------------------


def prefs(api: Any) -> dict[str, Any]:
    result: dict[str, Any] = api.get("/api/v1/interface-preferences").json()
    return result


@pytest.mark.django_db
def test_the_choice_is_saved_per_action_and_per_person(world):
    me, other = api_as(make_admin("switch-me")), api_as(make_user("switch-other"))
    assert prefs(me)["action_views"] == {}  # nothing chosen: the first view_mode entry rules
    me.patch(
        "/api/v1/interface-preferences", {"action_views": {"/projects": "list"}}, format="json"
    )
    me.patch("/api/v1/interface-preferences", {"action_views": {"/hosts": "card"}}, format="json")
    assert prefs(me)["action_views"] == {"/projects": "list", "/hosts": "card"}
    assert prefs(other)["action_views"] == {}
    assert "catalogue_view" not in prefs(me)  # one way: the old global choice is gone


@pytest.mark.django_db
def test_a_choice_must_name_a_view_the_action_offers(world):
    api = api_as(make_admin("switch-bad"))
    for body in ({"/projects": "bogus"}, {"/nowhere": "list"}, {"/roles": "workspace"}):
        reply = api.patch("/api/v1/interface-preferences", {"action_views": body}, format="json")
        assert reply.status_code == 400, body
    assert prefs(api)["action_views"] == {}


# 5. The loader refuses a view the model does not have --------------------------------------------


def with_role_view_mode(tmp_path: Path, mode: str):
    """The base data files, copied, with the Roles window listing `mode`."""
    base = base_module()
    data = list(base.manifest["data"])
    for rel in data:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(base.path / rel, tmp_path / rel)
    target = tmp_path / "accounts/views/accounts_role_views.xml"
    text = target.read_text(encoding="utf-8")
    target.write_text(
        re.sub(r'(name="view_mode">)[^<]*(<)', rf"\g<1>{mode}\g<2>", text, count=1),
        encoding="utf-8",
    )
    return target, Module("base", tmp_path, {**base.manifest, "data": data}, base.apps)


@pytest.mark.parametrize("mode", ["list,workspace,form", "form,list,missing"])
def test_a_view_mode_naming_a_view_the_model_lacks_is_refused_with_path_and_line(tmp_path, mode):
    target, module = with_role_view_mode(tmp_path, mode)
    lines = target.read_text(encoding="utf-8").splitlines()
    field = next(i for i, t in enumerate(lines, 1) if "view_mode" in t)
    with pytest.raises(ImproperlyConfigured) as caught:
        build_only(module)
    message = str(caught.value).replace("\\", "/")
    # the action's record line (as other window errors name) or its view_mode line
    assert any(f"accounts_role_views.xml:{n}" in message for n in (field - 4, field))
    assert mode.split(",")[1 if "workspace" in mode else 2] in str(caught.value)


def build_only(module: Any) -> Any:
    from django.urls import get_resolver

    from base.view_engine import xml_views

    _ = get_resolver().url_patterns
    return xml_views.build([module])


def test_the_same_copy_with_a_listed_view_builds(tmp_path):
    _, module = with_role_view_mode(tmp_path, "list,form")
    assert build_only(module).models["accounts.Role"]
