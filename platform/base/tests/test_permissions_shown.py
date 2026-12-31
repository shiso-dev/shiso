"""Screens show only permissions a feature reads (0148); the list cannot drift from the code."""

import ast
import csv
import pathlib

import pytest

from base.accounts import level_sets
from base.accounts.level_sets import GROUPS, READ_BY_FEATURES, SHOWN_GROUPS

from .authority_helpers import world as world
from .invitations_grants_helpers import api_as, make_admin
from .u6c1_permissions_helpers import dev

ROOT = pathlib.Path(__file__).resolve().parents[2]
ALL: set[str] = set(level_sets.LEVELS)
CHECKS = {"for_user", "for_people", "authority_of", "holds", "has_capability",
          "_capable", "holds_capability"}  # fmt: skip


# They work, and come to the role page later: the second one with the first real deploy, as long as
# it allows no more than the check of one.
NOT_SHOWN_YET = {"trigger_backup", "deploy_nonprod"}


def checked_in_code() -> set[str]:
    """Capabilities named in an authority check call in non-test source, or in an access row."""
    found: set[str] = set()
    for path in ROOT.rglob("*.py"):
        parts = path.relative_to(ROOT).parts
        if parts[0] in {"tests", ".venv"} or "migrations" in parts or path.name == "level_sets.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = {  # module-level `APPROVE = ...Capability.X`
            t.id: n.value
            for n in tree.body
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            fn = call.func
            if (fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")) not in CHECKS:
                continue
            for arg in call.args:
                arg = constants.get(arg.id, arg) if isinstance(arg, ast.Name) else arg
                if isinstance(arg, ast.Constant) and arg.value in ALL:
                    found.add(arg.value)
                elif isinstance(arg, ast.Attribute) and arg.attr.lower() in ALL:
                    found.add(arg.attr.lower())
                elif isinstance(arg, ast.Name) and arg.id.isupper() and arg.id.lower() in ALL:
                    found.add(arg.id.lower())  # a name of permission_keys
    for path in ROOT.rglob("ir.model.access.csv"):  # the access rows name a permission too
        with path.open(encoding="utf-8", newline="") as rows:
            found |= {row["permission"] for row in csv.DictReader(rows)} & ALL
    return found


def test_the_shown_list_matches_the_permissions_the_code_checks():
    checked = checked_in_code() - NOT_SHOWN_YET
    assert checked == READ_BY_FEATURES, (
        f"checked but not listed: {checked - READ_BY_FEATURES}; "
        f"listed but never checked: {READ_BY_FEATURES - checked}"
    )


def test_groups_hold_only_listed_permissions_and_no_group_is_empty():
    shown = {c for caps in SHOWN_GROUPS.values() for c in caps}
    assert shown == READ_BY_FEATURES <= {c for caps in GROUPS.values() for c in caps}
    assert all(SHOWN_GROUPS.values())


@pytest.mark.django_db
def test_the_person_page_lists_only_read_permissions_but_the_api_still_sets_any(world):
    admin, person = make_admin(), dev(world)
    api = api_as(admin)
    rows = api.get(f"/api/v1/models/accounts.user/{person.pk}").json()["permissions"]
    assert {r["capability"] for r in rows} == READ_BY_FEATURES
    hidden = sorted(ALL - READ_BY_FEATURES)[0]
    response = api.post(
        f"/api/v1/models/accounts.user/{person.pk}/actions/set_permission",
        {"capability": hidden, "level": "none"},
        format="json",
    )
    assert response.status_code < 300, response.content
