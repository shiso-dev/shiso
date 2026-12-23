"""Snapshots for MOD2 part 2b-ops: the Operation screens and the Operations menu before XML.

Taken from the Python declarations (`SHISO_WRITE_SNAPSHOT=1` rewrites them), so a test can show
nothing changed except the renames and the choices the owner settled (decision 0161, point 25).
"""

import json
from pathlib import Path
from typing import Any

from base.tests.invitations_grants_helpers import api_as
from base.tests.tenancy_snapshot import plain, without_added_parts, without_icons

DATA = Path(__file__).parent / "data"
VIEWS_FILE = DATA / "operations_views.json"
MENU_FILE = DATA / "operations_menu.json"
RENAMES_FILE = DATA / "operations_renames.json"
MODEL = "operations.Operation"
GROUPS = ("operations", "fleet.menu_operations")  # the key before and after the rename


def views_snapshot(declarations: dict[str, Any]) -> dict[str, Any]:
    return {MODEL: without_added_parts(plain(declarations[MODEL]))}


def menu_snapshot(people: dict[str, Any]) -> dict[str, Any]:
    """The Servers group of the navigation answer, for each person."""
    result: dict[str, Any] = {}
    for name, user in people.items():
        tree = api_as(user).get("/api/v1/navigation?version=2").json()
        result[name] = [app for app in without_icons(tree["apps"]) if app["key"] in GROUPS]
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
