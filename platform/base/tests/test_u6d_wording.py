"""U6d: the permission wording, help text and level meanings come from the one map in
accounts/level_sets.py; the role form and the person page read it."""

import re
from collections.abc import Iterator
from typing import Any

import pytest

from base.accounts import level_sets
from base.accounts.models import Grant, Role
from base.view_engine.declarations import Input
from base.view_engine.registry import declarations

from .authority_helpers import world as world
from .invitations_grants_helpers import api_as, make_admin, make_user

pytestmark = pytest.mark.django_db
ROLES = declarations()["accounts.Role"]


def walk(node: Any) -> Iterator[Any]:
    yield node
    for child in getattr(node, "children", ()):
        yield from walk(child)


def test_the_three_renames_and_the_group_name():
    labels = level_sets.CAPABILITY_LABELS
    assert labels["view_inventory"] == "View projects"
    assert labels["adopt_inventory"] == "Adopt databases"
    assert labels["discover_hosts"] == "Run scans"
    assert "Projects and deployments" in level_sets.GROUPS
    shown = " ".join([*labels.values(), *level_sets.GROUPS, *level_sets.LEVEL_LABELS.values()])
    assert not re.search(r"inventory|discover servers", shown, re.I)


def test_every_permission_and_level_has_one_plain_sentence():
    assert set(level_sets.CAPABILITY_HELP) == set(level_sets.LEVELS)
    assert set(level_sets.LEVEL_HELP) == set(level_sets.LEVEL_LABELS)
    for sentence in [*level_sets.CAPABILITY_HELP.values(), *level_sets.LEVEL_HELP.values()]:
        assert sentence.endswith(".") and len(sentence) <= 160 and "\n" not in sentence


def test_the_role_form_gives_each_permission_its_help():
    inputs = [n for n in walk(ROLES.form) if isinstance(n, Input)]
    assert len(inputs) == len(level_sets.READ_BY_FEATURES)  # hidden ones are not on the form (0148)
    assert {i.field: i.help for i in inputs} == {
        c: h for c, h in level_sets.CAPABILITY_HELP.items() if c in level_sets.READ_BY_FEATURES
    }


def test_the_role_form_choices_carry_the_level_meaning(world):
    api = api_as(make_admin("u6d-admin"))
    form = api.get("/api/v1/views/accounts.Role").json()["form"]
    node = next(n for n in walk_json(form) if n.get("field") == "approve_prod_change")
    choices = {c["value"]: c for c in node["input"]["choices"]}
    assert choices["all"]["description"] == level_sets.LEVEL_HELP["all"]
    assert choices["none"]["description"] == level_sets.LEVEL_HELP["none"]


def walk_json(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("children", []):
        yield from walk_json(child)


def test_the_person_page_rows_carry_help_and_level_meanings(world):
    person = make_user("u6d-dev")
    Grant.objects.create(user=person, role=Role.objects.get(key="developer"))
    api = api_as(make_admin("u6d-admin"))
    rows = {
        r["capability"]: r
        for r in api.get(f"/api/v1/models/accounts.user/{person.pk}").json()["permissions"]
    }
    row = rows["discover_hosts"]
    assert (
        row["label"] == "Run scans" and row["help"] == level_sets.CAPABILITY_HELP["discover_hosts"]
    )
    first = row["choices"][0]
    assert first == {"value": "same", "label": "Same as role", "description": first["description"]}
    assert first["description"] == "Uses the level from this person's role."
    assert len(row["choices"]) > 1
    for c in row["choices"][1:]:
        assert c["description"] == level_sets.level_help("discover_hosts", c["value"])
