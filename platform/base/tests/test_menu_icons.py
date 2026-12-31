"""Menu icons live on the menu records (`web_icon`), not in a table in the web code."""

import re
from pathlib import Path

import pytest

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.django_db
def test_the_menu_api_sends_the_icon_each_menu_record_declares(world):
    tree = api_as(make_admin("icons")).get("/api/v1/navigation?version=2").json()
    icons = {app["key"]: app.get("icon") for app in tree["apps"]}
    icons |= {item["key"]: item.get("icon") for app in tree["apps"] for item in app["items"]}
    assert icons["attention"] == "triangle-alert"
    assert icons["base.menu_projects"] == "folder-kanban"
    assert icons["fleet.menu_servers"] == "server"
    assert icons["monitoring.menu_monitoring"] == "heart-pulse"
    assert icons["base.menu_settings"] == "settings"
    # an app has an icon, and a page of Settings (below); an entry of a header has none
    assert [icons[k] for k in ("base.tenancy_project_menu", "base.tenancy_client_menu")] == [
        None,
        None,
    ]


def test_no_key_to_icon_table_in_the_web_code():
    """A table from menu keys to icons (the old NAV_ICONS) must not come back."""
    names = (ROOT / "web/src/lib/icon-names.ts").read_text(encoding="utf-8")
    assert re.findall(r"^export (?:const|type) (\w+)", names, re.M) == [
        "STAGE_ICONS",
        "KIND_ICONS",
        "IconName",
    ]


@pytest.mark.django_db
def test_the_pages_of_settings_bring_an_icon_for_the_list_on_the_left(world):
    tree = api_as(make_admin("settings-icons")).get("/api/v1/navigation?version=2").json()
    settings = next(app for app in tree["apps"] if app["key"] == "base.menu_settings")
    icons = {item["label"]: item.get("icon") for item in settings["items"]}
    expected = {
        "People and access": "users",
        "Roles": "shield-check",
        "Service accounts": "bot",
        "Security": "lock",
        "Backups": "database",
        "Code": "code-xml",
        "Deployments": "layers",
        "Modules": "package",
        "Outgoing mail": "mail",
        "Alert rules": "siren",
        "Alert channels": "send",
        "Alert recipients": "contact",
        "Maintenance windows": "wrench",
        "Configuration": "file-cog",
        "Secrets": "key-round",
        "Audit log": "scroll-text",
    }
    assert {name: icons[name] for name in expected} == expected
    # the button that chooses a table's columns has this one, and stands on the same page
    assert "sliders-horizontal" not in icons.values()
