"""Snapshots for MOD2 part 2c-views: the discovery screens, the Servers menu, the Environment
page's Operations tab and the Project's adopt button, taken from the Python declarations and hooks
before they moved to XML (`SHISO_WRITE_SNAPSHOT=1` rewrites them).

Two forms: the declarations (`plain`), and what each person is sent (`/api/v1/views/<model>`,
without its hash, which covers the node keys). A person with `adopt_inventory` at `assigned`, and
one at `all`, are added to the usual five, to show the adopt button follows `may_adopt`.
"""

import json
from pathlib import Path
from typing import Any

from base.accounts.models import Grant, Role, RoleCapability, User
from base.tests.access_snapshot import people as usual_people
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.tenancy_snapshot import plain, without_added_parts, without_icons

DATA = Path(__file__).parent / "data"
VIEWS_FILE = DATA / "discovery_views.json"
WIRE_FILE = DATA / "discovery_wire.json"
MENU_FILE = DATA / "discovery_menu.json"
RENAMES_FILE = DATA / "discovery_renames.json"
MODELS = (
    "discovery.Resource",
    "discovery.Candidate",
    "agents.Host",
    "tenancy.Project",
    "tenancy.Environment",
)
ITEMS = ("fleet.agents_host_menu", "discovery.discovery_candidate_menu")  # were the servers group


def people(world: Any) -> dict[str, User]:
    """The usual five, and three who can discover hosts and see Discovery: adopting at `assigned`,
    at `all`, and not at all (the Project page's button follows only the adopting level)."""
    result = usual_people(world)
    for name, level in (
        ("adopter_assigned", "assigned"),
        ("adopter_all", "all"),
        ("discoverer", "none"),
    ):
        role = Role.objects.create(key=name, name=name)
        for capability, held in (
            ("view_inventory", "all"),
            ("discover_hosts", "all"),
            ("adopt_inventory", level),
        ):
            RoleCapability.objects.create(role=role, capability=capability, level=held)
        user = make_user(f"snap-{name}")
        Grant.objects.create(user=user, role=role, client=world.a)
        result[name] = user
    return result


def views_snapshot(declarations: dict[str, Any]) -> dict[str, Any]:
    return {model: without_added_parts(plain(declarations[model])) for model in MODELS}


def wire_snapshot(everyone: dict[str, User]) -> dict[str, Any]:
    """The `/api/v1/views/<model>` answer for each person and model, with no hash."""
    result: dict[str, Any] = {}
    for name, user in everyone.items():
        api = api_as(user)
        out: dict[str, Any] = {}
        for model in MODELS:
            response = api.get(f"/api/v1/views/{model}")
            body = response.json() if response.status_code == 200 else {}
            body.pop("hash", None)
            out[model] = {"status": response.status_code, **without_added_parts(body)}
        result[name] = out
    return result


def menu_snapshot(everyone: dict[str, User]) -> dict[str, Any]:
    """The servers entries of the navigation answer, for each person, whatever app holds them."""
    result: dict[str, Any] = {}
    for name, user in everyone.items():
        tree = api_as(user).get("/api/v1/navigation?version=2").json()
        items = [i for app in without_icons(tree["apps"]) for i in app["items"]]
        result[name] = [{"key": "", "items": [i for i in items if i["key"] in ITEMS]}]
    return result


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
