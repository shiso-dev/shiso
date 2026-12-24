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
    assert icons["attention"] == "bell"
    assert icons["base.menu_fleet"] == "server"
    assert icons["monitoring.menu_monitoring"] == "heart-pulse"
    assert icons["base.menu_settings"] == "settings"
    # only an app has an icon; an entry has none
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
