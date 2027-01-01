"""Discovery screens, the Servers menu, the Environment page's Operations tab and the Project's
adopt button on XML (MOD2 part 2c-views, decisions 0161 to 0163).

(a) the XML-built declarations, what each person is sent and the Servers menu equal the snapshots
taken from the Python declarations and hooks, after the rename map; (b) the adopt button and the
bulk action show exactly for whoever `may_adopt` allows; (c) the hooks and the Python screens are
gone; (d) stored column choices follow the migration, both ways.
"""

import json
import os
import re
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.authority import AuthorityContext
from base.accounts.models import ColumnPreference
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_user
from base.tests.tenancy_snapshot import by_entry, dump, entries, renamed, settle_cards
from base.view_engine.registry import declarations
from discovery.adoption import may_adopt
from discovery.workspace import KIND_LABELS
from fleet.tests.agents_snapshot import RENAMES_FILE as AGENTS_RENAMES
from fleet.tests.agents_snapshot import renamed_menu

from .discovery_snapshot import (
    MENU_FILE,
    RENAMES_FILE,
    VIEWS_FILE,
    WIRE_FILE,
    load,
    menu_snapshot,
    people,
    views_snapshot,
    wire_snapshot,
)

ROOT = Path(settings.BASE_DIR)
ADOPT = frozenset({"all", "assigned"})


def whole_numbers(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: whole_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [whole_numbers(v) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def same_kinds(value: Any) -> Any:
    """A resource kind is worded once, by the model's choices (it was "Runtime" in the filter
    chooser and "Odoo service" in the group labels): compare the values here, the words below."""
    if isinstance(value, dict):
        out = {k: same_kinds(v) for k, v in value.items()}
        values = {c["value"] for c in out.get("choices", ())}
        if values == set(KIND_LABELS):
            out["choices"] = sorted(values)
        return out
    if isinstance(value, list):
        return [same_kinds(v) for v in value]
    return value


def by_action_key(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(actions, key=lambda action: action["key"])


def rename_wire(node: Any, table: dict[str, str]) -> Any:
    """Rename the nodes of a trimmed list or form (through `children` only: the group-by,
    search and filter options carry keys that are not node keys)."""
    out = dict(node)
    if node.get("key") in table and "type" in node:
        out["key"] = table[node["key"]]
    if "children" in node:
        out["children"] = [rename_wire(child, table) for child in node["children"]]
    return out


# (a) The screens, what each person is sent, and the menu ---------------------------------------


def test_the_declarations_equal_the_snapshot_after_the_rename_map():
    if os.environ.get("SHISO_WRITE_SNAPSHOT"):
        return
    renames = load(RENAMES_FILE)
    expected, used = renamed(load(VIEWS_FILE), renames)
    taken = load_plain(views_snapshot(declarations()))
    # `verbs` are read from the model API now, and actions follow the order of the nodes naming
    # them; `environment.operations` named no node, and the answer never sent it.
    for model in expected:
        expected[model]["verbs"] = taken[model]["verbs"]
        expected[model]["actions"] = by_action_key(expected[model]["actions"])
        taken[model]["actions"] = by_action_key(taken[model]["actions"])
    expected["tenancy.Environment"]["actions"] = []
    settle_cards(expected)
    # A record's own page also carries its own values of settings.
    expected["agents.Host"]["detail_serializer"] = "fleet.agents.api.HostDetailSerializer"
    # A resource's own page also has its logs and its chatter.
    expected["discovery.Resource"]["detail_serializer"] = "discovery.api.ResourceDetailSerializer"
    expected["tenancy.Project"]["detail_serializer"] = "base.tenancy.api.ProjectDetailSerializer"
    state_as_status(expected)
    assert dump(taken) == dump(expected)
    assert entries(renames)[0] == used, "rename entries that matched nothing"


def state_as_status(node: Any) -> None:
    """A resource's state is a badge now; the snapshot drew it as text. A server not yet
    enrolled is worded as the card words it."""
    if isinstance(node, dict):
        if node.get("field") == "state_label":
            node["widget"] = "status"
        if "pending" in (node.get("value"), node.get("key")) and node.get("label") == "Pending":
            node["label"] = "Waiting to enrol"
    for value in (
        node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
    ):
        state_as_status(value)


WHO_ADDS = "Only people with the permission Add clients and projects can add one."


def nothing_is_created(models: dict[str, Any]) -> None:
    """Resources and candidates are found, never typed in: their API takes no new one, and the
    snapshot still said that everybody may."""
    for model in ("discovery.Resource", "discovery.Candidate"):
        if "create" in models.get(model, {}):
            models[model]["create"] = {"allowed": False}


def projects_are_added_by_permission(expected: dict[str, Any]) -> None:
    """Adding a project is a permission, no longer the administrator's alone: developers and
    consultants hold it, and whoever was refused before reads who may."""
    for person, models in expected.items():
        create = models.get("tenancy.Project", {}).get("create", {})
        if create.get("reason") != "Your role does not allow adding projects.":
            continue
        models["tenancy.Project"]["create"] = (
            {"allowed": True}
            if person in ("developer", "functional_consultant")
            else {"allowed": False, "quiet": True, "reason": WHO_ADDS}
        )


def without_model_words(node: Any) -> Any:
    """The labels and looks the model gives a field or a card are not part of the screen's
    declaration (a group-by's labels are, and stay)."""
    if isinstance(node, list):
        return [without_model_words(item) for item in node]
    if not isinstance(node, dict):
        return node
    given = {"labels", "looks"} if node.get("type") == "field" or "statuses" in node else set()
    unset = {k for k in ("tag", "tag_widget") if node.get(k) == ""}  # keys cards gained since
    # projects had no filter before "With open incidents", and an empty group of them has no label
    if node.get("type") == "filters" and not node["children"]:
        unset.add("label")
    return {k: without_model_words(v) for k, v in node.items() if k not in given | unset}


def load_plain(snapshot: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(dump(snapshot))
    return result


@pytest.mark.django_db
def test_every_person_is_sent_the_same_screens_after_the_rename_map(world):  # noqa: F811
    taken = wire_snapshot(people(world))
    if os.environ.get("SHISO_WRITE_SNAPSHOT"):
        WIRE_FILE.write_text(dump(taken), encoding="utf-8")
        return
    renames = load(RENAMES_FILE)["views"]
    expected = load(WIRE_FILE)
    for models in expected.values():
        for answer in models.values():
            for root in ("list", "form"):
                if root in answer:
                    table = renames.get(answer[root]["key"], {})
                    answer[root] = rename_wire(answer[root], table)
            if "actions" in answer:
                answer["actions"] = by_action_key(answer["actions"])
    for models in taken.values():
        for answer in models.values():
            if "actions" in answer:
                answer["actions"] = by_action_key(answer["actions"])
    state_as_status(expected)
    for models in expected.values():
        settle_cards(models)
        nothing_is_created(models)
    projects_are_added_by_permission(expected)
    taken = without_model_words(taken)
    # `weight="2"` is 2.0 in XML and 2 in Python: the same number on the wire.
    assert dump(same_kinds(whole_numbers(taken))) == dump(same_kinds(whole_numbers(expected)))


@pytest.mark.django_db
def test_the_menu_equals_the_snapshot_after_the_rename_map_for_every_person(world):  # noqa: F811
    taken = menu_snapshot(people(world))
    if os.environ.get("SHISO_WRITE_SNAPSHOT"):
        MENU_FILE.write_text(dump(taken), encoding="utf-8")
        return
    expected, _ = renamed_menu(load(MENU_FILE), load(AGENTS_RENAMES))
    assert dump(by_entry(taken)) == dump(by_entry(expected))


def test_a_resource_kind_is_worded_once_by_the_model_and_the_screens_follow_it():
    from discovery.models import Resource

    assert KIND_LABELS == {kind: Resource.Kind(kind).label for kind in KIND_LABELS}
    groups = {g.key: g for g in declarations()["discovery.Candidate"].list.group_by}
    assert groups["kind"].labels == KIND_LABELS
    assert [f.key for f in declarations()["discovery.Candidate"].filters.children] == list(
        KIND_LABELS
    )


# (b) The adopt button and the bulk action ------------------------------------------------------


def names(node: dict[str, Any] | None) -> set[str]:
    if node is None:
        return set()
    found = {node.get("key", "")}
    for child in node.get("children", []):
        found |= names(child)
    return found


@pytest.mark.django_db
def test_the_adopt_button_and_the_bulk_action_show_exactly_for_whoever_may_adopt(world):  # noqa: F811
    everyone = people(world)
    taken = wire_snapshot(everyone)
    shown = {
        person: (
            "project.adopt" in names(models["tenancy.Project"].get("form")),
            "bulk" in models["discovery.Candidate"].get("list", {}),
        )
        for person, models in taken.items()
    }
    allowed = {
        person: may_adopt(AuthorityContext.for_user(user, "adopt_inventory", ADOPT))
        for person, user in everyone.items()
    }
    assert {person for person, ok in allowed.items() if ok} == {
        "administrator",
        "adopter_assigned",
        "adopter_all",
    }
    assert shown == {person: (ok, ok) for person, ok in allowed.items()}


def test_the_adopt_button_carries_the_who_of_the_access_rows():
    form = declarations()["tenancy.Project"].form
    button = next(n for n in walk(form.children) if getattr(n, "action", "") == "project.adopt")
    assert button.groups == "adopt_inventory:assigned"
    bulk = declarations()["discovery.Candidate"].list.bulk
    assert bulk is not None and bulk.groups == "adopt_inventory:assigned"


def walk(nodes: Any) -> Any:
    for node in nodes:
        yield node
        yield from walk(getattr(node, "children", ()))


# (c) The hooks and the Python screens are gone -------------------------------------------------

GONE_WORDS = ("register_" + "view_parts", "register_" + "predicate", "PRE" + "DICATES")


def test_the_view_hooks_and_predicates_are_gone_from_the_platform():
    pattern = re.compile("|".join(GONE_WORDS))
    found = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in ROOT.rglob("*.py")
        if "node_modules" not in path.parts and ".venv" not in path.parts
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line) and path.name != Path(__file__).name
    ]
    assert found == []
    assert not (ROOT / "base/view_engine/predicates.py").exists()


def test_the_python_screens_are_gone_and_the_files_are_listed():
    for gone in ("discovery/views_ui.py", "discovery/navigation.py", "fleet/agents/navigation.py"):
        assert not (ROOT / gone).exists(), gone
    discovery = (ROOT / "discovery/__manifest__.py").read_text(encoding="utf-8")
    fleet = (ROOT / "fleet/__manifest__.py").read_text(encoding="utf-8")
    for name in (
        "discovery_resource_views",
        "discovery_candidate_views",
        "agents_host_views",
        "tenancy_project_views",
        "discovery_menus",
    ):
        assert f"views/{name}.xml" in discovery
    assert "agents/views/agents_menus.xml" in fleet
    assert "operations/views/tenancy_environment_views.xml" in fleet


# (d) Stored column choices ---------------------------------------------------------------------

MIGRATION = "base.accounts.migrations.0028_rename_discovery_keys"
BEFORE = [("accounts", "0027_rename_fleet_operations_keys")]
AFTER = [("accounts", "0028_rename_discovery_keys")]
OLD = {
    "resources.list": ["name", "kind", "host", "state", "observation", "zzz"],
    "discovery.list": ["name", "kind", "host", "first_seen", "isolation", "looks_like"],
    "clients.list": ["name", "kind"],  # another list: not ours
}
NEW = {
    "resources.list": ["name", "kind_label", "host_name", "state_label", "observation", "zzz"],
    "discovery.list": [
        "name",
        "kind_label",
        "host_name",
        "first_seen",
        "isolation_label",
        "looks_like",
    ],
    "clients.list": ["name", "kind"],
}


def stored() -> dict[str, list[str]]:
    return {row.view_key: row.columns for row in ColumnPreference.objects.all()}


def test_the_migration_table_is_the_list_part_of_the_rename_map():
    renames = load(RENAMES_FILE)["views"]
    table = import_module(MIGRATION).DISCOVERY_RENAMES
    assert table == {view: keys for view, keys in renames.items() if view.endswith(".list")}


@pytest.mark.django_db(transaction=True)
def test_stored_columns_follow_the_rename_forward_and_back():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(BEFORE)
        user = make_user("renames-discovery")
        for view_key, columns in OLD.items():
            ColumnPreference.objects.create(user=user, view_key=view_key, columns=columns)
        MigrationExecutor(connection).migrate(AFTER)
        assert stored() == NEW
        MigrationExecutor(connection).migrate(BEFORE)
        assert stored() == OLD
    finally:
        MigrationExecutor(connection).migrate(leaves)
