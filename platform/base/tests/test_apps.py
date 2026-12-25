"""Every top-level menu is an app with a tile (Odoo's app switcher)."""

from pathlib import Path
from typing import Any

import pytest

from base.accounts.models import Grant, Role
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.test_xml_views import addon, build
from base.view_engine.registry import declarations

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def screens_loaded():
    declarations()  # fills the model API registry the XML loader reads


def apps_of(user: Any) -> list[tuple[str, list[str]]]:
    tree = api_as(user).get("/api/v1/navigation?version=2").json()
    return [
        (app["label"], [item["label"] for item in app["items"]])
        for app in tree["apps"]
        if app["key"]
        not in ("attention", "mail.menu_inbox", "account")  # not apps: the header has them
    ]


def test_an_administrators_apps(world):
    projects, servers, monitoring, settings = apps_of(make_admin("apps-admin"))
    assert projects == ("Projects", ["Projects", "Clients"])
    assert servers == ("Servers", ["Servers", "Discovery", "Operations"])
    assert monitoring == ("Monitoring", ["Incidents", "Delivery log"])
    assert settings[0] == "Settings"
    assert settings[1][:2] == ["People and access", "Roles"]


def test_a_consultants_apps(world):
    user = make_user("apps-consultant")
    Grant.objects.create(
        user=user, role=Role.objects.get(key="functional_consultant"), client=world.a
    )
    assert apps_of(user) == [
        ("Projects", ["Projects", "Clients"]),
        ("Servers", ["Operations"]),
        ("Monitoring", ["Incidents"]),
    ]


def test_with_only_base_the_apps_are_projects_and_settings():
    groups = sorted(build().groups, key=lambda group: group.order)
    assert [group.label for group in groups] == ["Projects", "Settings"]
    assert [item.label for item in groups[0].items] == ["Projects", "Clients"]


def test_an_add_ons_top_level_menu_is_an_app(tmp_path: Path):
    xml = (
        '<odoo><menuitem id="top" name="Backups" sequence="50" web_icon="database"/>'
        '<menuitem id="one" name="Backups" parent="top" action="base.tenancy_project_action"/>'
        '<menuitem id="bare" name="Bare" sequence="60"/>'
        '<menuitem id="two" name="Bare" parent="bare" action="base.tenancy_client_action"/></odoo>'
    )
    groups = {g.key: g for g in build(addon(tmp_path, "ext", {"menus.xml": xml})).groups}
    top, bare = groups["ext.top"], groups["ext.bare"]
    assert (top.label, top.icon, top.order) == ("Backups", "database", 50)
    assert [item.key for item in top.items] == ["ext.one"]
    assert (bare.icon, bare.order) == ("", 60)  # no web_icon is allowed; an unknown one is not


def test_clients_is_an_item_and_projects_keeps_only_environments():
    tree = api_as(make_admin("apps-b4")).get("/api/v1/navigation?version=2").json()
    items = {item["key"]: item for app in tree["apps"] for item in app["items"]}
    assert items["base.tenancy_client_menu"]["route"] == "/clients"
    routes = items["base.tenancy_project_menu"]["action"]["child_routes"]
    assert "/environments" in routes
    assert "/clients" not in routes
