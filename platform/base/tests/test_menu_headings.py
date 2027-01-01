"""A third menu level: app > heading > item (Odoo's App > Configuration > Rules)."""

from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.tests.authority_helpers import grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.test_xml_views import addon, build
from base.view_engine import menu, xml_views
from base.view_engine.registry import declarations

PROJECTS = "base.tenancy_project_action"
CLIENTS = "base.tenancy_client_action"
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def screens_loaded():
    declarations()  # fills the model API registry the XML loader reads


def top(id: str = "top") -> str:
    return f'<menuitem id="{id}" name="{id.title()}"/>'


def heading(id: str, parent: str, sequence: int = 10, extra: str = "") -> str:
    return (
        f'<menuitem id="{id}" name="{id.title()}" parent="{parent}" sequence="{sequence}" {extra}/>'
    )


def item(id: str, parent: str, sequence: int = 10, action: str = PROJECTS, extra: str = "") -> str:
    return (
        f'<menuitem id="{id}" name="{id.title()}" parent="{parent}" action="{action}" '
        f'sequence="{sequence}" {extra}/>'
    )


def built(tmp_path, *lines: str, name: str = "ext") -> Any:
    text = f"<odoo>{''.join(lines)}</odoo>"
    return build(addon(tmp_path, name, {"menus.xml": text}))


def group_of(result: Any, key: str = "ext.top") -> Any:
    return next(g for g in result.groups if g.key == key)


def request_of(user: Any) -> Request:
    request = Request(APIRequestFactory().get("/"))
    request.user = user
    return request


def serving(monkeypatch, result: Any) -> None:
    monkeypatch.setattr(xml_views, "load", lambda: result)


def app_of(tree: dict[str, Any], key: str) -> dict[str, Any]:
    return next(a for a in tree["apps"] if a["key"] == key)


def test_a_menu_with_a_parent_no_action_and_submenus_is_a_heading(tmp_path, monkeypatch):
    result = built(tmp_path, top(), heading("setup", "top"), item("a", "setup"))
    serving(monkeypatch, result)
    entry = app_of(menu.navigation_for(request_of(make_admin("h1"))), "ext.top")["items"][0]
    assert entry["key"] == "ext.a"
    assert entry["section"] == {"key": "ext.setup", "label": "Setup"}


def test_entries_and_headings_are_ordered_by_sequence_and_a_headings_items_stay_together(tmp_path):
    result = built(
        tmp_path,
        top(),
        item("last", "top", 90),
        heading("setup", "top", 50),
        item("second", "setup", 20),
        item("first_in", "setup", 10, CLIENTS),
        item("lead", "top", 5),
        # a sequence below the heading's own does not move the item out of its heading
        item("tiny", "setup", 1),
    )
    keys = [i.key for i in group_of(result).items]
    assert keys == ["ext.lead", "ext.tiny", "ext.first_in", "ext.second", "ext.last"]


@pytest.mark.parametrize(
    "lines, message",
    [
        (
            (heading("setup", "top"), heading("inner", "setup"), item("a", "inner")),
            "a heading belongs directly under a top-level menu",
        ),
        (
            (item("a", "top"), item("b", "a")),
            "a submenu of an item must have active=False",
        ),
        (
            (heading("setup", "top"), item("a", "setup"), item("b", "a")),
            "a submenu of an item must have active=False",
        ),
    ],
)
def test_refused_with_path_and_line(tmp_path, lines, message):
    with pytest.raises(ImproperlyConfigured) as error:
        built(tmp_path, top(), *lines)
    assert "ext/menus.xml:1" in str(error.value)
    assert message in str(error.value)


def test_a_person_who_sees_nothing_under_a_heading_does_not_get_it(world):
    developer = make_user("dev")
    grant(developer, "developer", client=world.a)
    tree = api_as(developer).get("/api/v1/navigation?version=2").json()
    assert [i["label"] for i in app_of(tree, "monitoring.menu_monitoring")["items"]] == [
        "Incidents"
    ]
    assert "Alert rules" not in str(tree)


def test_the_alert_setup_is_under_the_alerts_heading_of_settings():
    tree = api_as(make_admin("h2")).get("/api/v1/navigation?version=2").json()
    items = app_of(tree, "base.menu_settings")["items"]
    assert [i["label"] for i in items if i.get("section", {}).get("label") == "Alerts"] == [
        "Alert rules",
        "Alert channels",
        "Alert recipients",
        "Maintenance windows",
    ]
    assert [i["label"] for i in app_of(tree, "monitoring.menu_monitoring")["items"]] == [
        "Incidents",
        "Delivery log",
    ]


def test_an_add_on_adds_to_another_modules_heading(tmp_path):
    base = addon(
        tmp_path,
        "one",
        {"menus.xml": f"<odoo>{top()}{heading('setup', 'top')}{item('a', 'setup')}</odoo>"},
    )
    other = addon(
        tmp_path,
        "two",
        {"menus.xml": f"<odoo>{item('b', 'one.setup', 20, CLIENTS)}</odoo>"},
        ["one"],
    )
    group = group_of(build(base, other), "one.top")
    assert [(i.key, i.section) for i in group.items] == [
        ("one.a", ("one.setup", "Setup")),
        ("two.b", ("one.setup", "Setup")),
    ]


def test_an_inactive_heading_is_hidden_with_its_items(tmp_path):
    base = addon(
        tmp_path,
        "one",
        {
            "menus.xml": f"<odoo>{top()}{heading('setup', 'top')}{item('a', 'setup')}"
            f"{item('keep', 'top', 90)}</odoo>"
        },
    )
    other = addon(
        tmp_path,
        "two",
        {"menus.xml": '<odoo><menuitem id="one.setup" active="False"/></odoo>'},
        ["one"],
    )
    assert [i.key for i in group_of(build(base, other), "one.top").items] == ["one.keep"]


def test_a_heading_that_no_module_fills_is_not_drawn(tmp_path):
    result = built(tmp_path, top(), heading("setup", "top"), item("a", "top"))
    assert [i.key for i in group_of(result).items] == ["ext.a"]


def test_a_heading_whose_items_are_all_inactive_does_not_stop_the_start(tmp_path):
    result = built(
        tmp_path, top(), heading("setup", "top"), item("a", "setup", extra='active="False"')
    )
    assert group_of(result).items == ()


def test_an_item_without_a_heading_has_no_section_key():
    tree = api_as(make_admin("h3")).get("/api/v1/navigation?version=2").json()
    assert "section" not in app_of(tree, "attention")["items"][0]


def test_a_client_action_under_a_heading_is_still_found(tmp_path, monkeypatch):
    action = (
        '<record id="act" model="ir.actions.client"><field name="name">X</field>'
        '<field name="tag">ext.tool</field><field name="path">/ext-tool</field></record>'
    )
    result = built(tmp_path, top(), action, heading("setup", "top"), item("a", "setup", 10, "act"))
    serving(monkeypatch, result)
    response = api_as(make_admin("h4")).get("/api/v1/client-actions/ext.tool?route=/ext-tool")
    assert response.status_code == 200, response.content


def test_the_hash_changes_with_a_headings_label(tmp_path, monkeypatch):
    user = make_admin("h5")
    results = [
        built(
            tmp_path,
            top(),
            f'<menuitem id="setup" name="{label}" parent="top"/>',
            item("a", "setup"),
        )
        for label in ("Setup", "Configuration")
    ]
    hashes = []
    for result in results:
        serving(monkeypatch, result)
        hashes.append(menu.navigation_for(request_of(user))["hash"])
    assert hashes[0] != hashes[1]


def test_version_one_of_the_answer_has_the_same_fields_as_before():
    tree = api_as(make_admin("h6")).get("/api/v1/navigation?version=1").json()
    assert {frozenset(i) for app in tree["apps"] for i in app["items"]} == {
        frozenset({"key", "label", "route"})
    }
