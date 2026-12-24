"""Snapshots for MOD2 part 2b-views: the `agents.Host` screens and the Servers menu before XML.

Taken from the Python declarations (`SHISO_WRITE_SNAPSHOT=1` rewrites them), with the `discovery`
view parts applied, so a test can show nothing changed except the renames.
"""

import json
from pathlib import Path
from typing import Any

from base.tests.invitations_grants_helpers import api_as
from base.tests.tenancy_snapshot import plain, without_added_parts, without_icons

DATA = Path(__file__).parent / "data"
VIEWS_FILE = DATA / "agents_views.json"
MENU_FILE = DATA / "agents_menu.json"
RENAMES_FILE = DATA / "agents_renames.json"
MODEL = "agents.Host"
ITEMS = ("fleet.agents_host_menu", "discovery.discovery_candidate_menu")  # were the servers group


def views_snapshot(declarations: dict[str, Any]) -> dict[str, Any]:
    return {MODEL: without_added_parts(plain(declarations[MODEL]))}


def menu_snapshot(people: dict[str, Any]) -> dict[str, Any]:
    """The servers entries of the navigation answer, for each person, whatever app holds them."""
    result: dict[str, Any] = {}
    for name, user in people.items():
        tree = api_as(user).get("/api/v1/navigation?version=2").json()
        items = [i for app in without_icons(tree["apps"]) for i in app["items"]]
        result[name] = [{"key": "", "items": [i for i in items if i["key"] in ITEMS]}]
    return result


def renamed_menu(old: dict[str, Any], renames: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    used: set[str] = set()
    result: dict[str, Any] = {}
    for person, apps in old.items():
        out = []
        for app in apps:
            entry = renames["menu"].get(app["key"])
            if entry is not None:
                used.add(app["key"])
                items = []
                for item in app["items"]:
                    new = entry["items"].get(item["key"])
                    if new:
                        used.add(f"{app['key']}:{item['key']}")
                    items.append({**item, "key": new or item["key"]})
                app = {**app, "key": entry["key"], "items": items}
            out.append(app)
        result[person] = out
    return result, used


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
