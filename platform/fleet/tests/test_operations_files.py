"""`operations.Operation` screens and the Operations menu on XML (MOD2 part 2b-ops, 0161 point 25).

(a) the XML-built declarations and menu equal the snapshots taken from the Python declarations,
after the rename map and the changes the owner settled; (b) `status` is a stored field computed
from `state`; (c) `can_revise` and `can_cancel` follow the Python sets; (d) stored column choices
follow the migration, both ways; (e) the Python screens are gone.
"""

import os
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import ColumnPreference
from base.tests.access_snapshot import people
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.tenancy_snapshot import by_entry, dump, entries, renamed
from base.tracking import track
from base.view_engine.domains import holds, parse
from base.view_engine.registry import declarations
from fleet.operations.approvals import REVISABLE
from fleet.operations.decisions import CANCELABLE
from fleet.operations.models import Operation
from fleet.operations.read_api import STATUS_WORDS

from .operations_helpers import create
from .operations_snapshot import (
    MENU_FILE,
    MODEL,
    RENAMES_FILE,
    VIEWS_FILE,
    load,
    menu_snapshot,
    renamed_menu,
    views_snapshot,
)

WRITE = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))
FLEET = Path(__file__).resolve().parents[1]
OPERATIONS = FLEET / "operations"
STATES = Operation.State.values
WORDS = list(dict.fromkeys(STATUS_WORDS.values()))


PLAN_HELP = "\n".join(
    (
        "What the operation does on the server, one line per change; "
        "+\u00a0is added, −\u00a0is removed.",
        "Release in use: the version of the code that runs.",
        "Add-ons path: the folders Odoo loads modules from, in this order.",
        "Also affects: other environments that use the same files or service.",
    )
)


def settled(expected: dict[str, Any]) -> dict[str, Any]:
    """The renamed snapshot plus exactly what the owner settled (0161 point 25) and the loader
    derives: nothing else may differ."""
    declaration = expected[MODEL]
    group_by = declaration["list"]["group_by"]
    # e. Grouping reads the choices of the stored `status`: the words, not the 11 states.
    state = next(g for g in group_by if g["key"] == "state")
    state.update(key="status", field="status", labels={word: word for word in WORDS})
    # A date that is never empty still gets the generated "No <label>" for an empty group.
    for group in group_by:
        if group["key"] in ("created_at", "updated_at"):
            group["labels"] = {"": f"No {group['label'].lower()}"}
    # g. A filter named after a status word asks for that word: one that waits is "Queued".
    for node in walk_plain(declaration):
        if node.get("_type") == "Filter" and node["domain"][0][0] == "state":
            node["domain"] = [["status", "in", [node["label"]]]]
    # b. `invisible` holds the negated domain, read by the record-rule parser.
    form = {node["key"]: node for node in walk_plain(declaration["form"]) if "key" in node}
    form["rejection_reason"]["visible"] = ["!", ["rejection_reason", "=", ""]]
    form["blocked_resources"]["visible"] = ["!", ["has_blocked_resources", "=", False]]
    # f. Revise and Cancel hide by `invisible` over the API answers; the others over the `state`
    # (decision 0169, point 7: `states` is gone).
    for key, answer in (("revise", "can_revise"), ("cancel", "can_cancel")):
        form[key]["visible"] = ["!", [answer, "=", False]]
    # nor while a queued one has a valid approval
    form["approve"]["visible"] = [
        "!",
        "|",
        ["state", "not in", ["waiting_for_approval", "queued"]],
        "&",
        ["state", "=", "queued"],
        ["passed_approval", "=", True],
    ]
    form["reject"]["visible"] = ["!", ["state", "!=", "waiting_for_approval"]]
    for key in ("fail", "retry"):
        form[key]["visible"] = ["!", ["state", "!=", "needs_attention"]]
    # The result and the plan are drawn as rows, never as JSON; the plan's digest sits with the
    # other technical details.
    form["latest_plan"]["widget"] = form["result"]["widget"] = "detail_rows"
    form["latest_plan"]["hide"] = "digest,id,targets,step_id,host_id,probe,resource"
    page = next(
        node
        for node in walk_plain(declaration["form"])
        if form["result"] in node.get("children", [])
    )
    ids = {**form["result"], "key": "plan_identifiers", "field": "plan_identifiers"}
    page["children"].insert(0, {**ids, "label": "Plan identifiers"})
    # The tab Plan is one list of the changes; the stored plan sits with the technical details.
    plan = next(n for n in walk_plain(declaration["form"]) if n.get("key") == "plan")
    page["children"].insert(1, plan["children"][0])
    changes = {"key": "plan_rows", "field": "plan_rows", "label": "Changes", "block": True}
    plan["children"] = [{**form["result"], **changes, "widget": "line_table", "help": PLAN_HELP}]
    # Steps is a page only when there are steps; a waiting operation says who can approve.
    steps = next(n for n in walk_plain(declaration["form"]) if n.get("key") == "steps_tab")
    steps["visible"] = ["!", ["has_steps", "=", False]]
    approvals = next(n for n in walk_plain(declaration["form"]) if n.get("key") == "approvals_tab")
    timeline = approvals["children"][0]
    note = {**form["result"], "key": "approval_note", "field": "approval_note", "widget": "text"}
    approvals["children"].insert(
        0, {**note, "label": "Approvals", "visible": ["!", ["approval_note", "=", ""]]}
    )
    timeline["visible"] = ["!", ["approval_note", "!=", ""]]
    form["latest_plan"]["help"] = "The plan as SHISO stores it, for support."
    for section in (ids, form["latest_plan"], form["result"]):
        next(n for n in page["children"] if n["key"] == section["key"])["block"] = True  # headed
    # An operation that is for one environment names it in place of its targets.
    targets = form["targets"]
    targets["visible"] = ["!", ["environment", "!=", None]]
    details = next(n for n in walk_plain(declaration["form"]) if targets in n.get("children", []))
    named = {**targets, "key": "environment", "field": "environment", "label": "Environment"}
    details["children"].insert(0, {**named, "visible": None})
    # The verbs now come from the model API, in the order its registration lists them.
    declaration["verbs"] = ["delete", "approve", "reject", "revise", "cancel", "fail", "retry"]
    return expected


def walk_plain(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk_plain(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk_plain(item)


def test_the_views_equal_the_snapshot_after_the_rename_map():
    if WRITE:
        VIEWS_FILE.write_text(dump(views_snapshot(declarations())), encoding="utf-8")
        return
    renames = load(RENAMES_FILE)
    expected, used = renamed(load(VIEWS_FILE), renames)
    assert dump(views_snapshot(declarations())) == dump(settled(expected))
    assert entries(renames)[0] == used, "rename entries that matched nothing"


@pytest.mark.django_db
def test_the_menu_equals_the_snapshot_after_the_rename_map_for_every_person(world):  # noqa: F811
    taken = menu_snapshot(people(world))
    if WRITE:
        MENU_FILE.write_text(dump(taken), encoding="utf-8")
        return
    renames = load(RENAMES_FILE)
    expected, used = renamed_menu(load(MENU_FILE), renames)
    assert dump(by_entry(taken)) == dump(by_entry(expected))
    assert used == entries(renames)[1]


def test_the_python_screens_are_gone_and_the_files_are_listed():
    assert not (OPERATIONS / "views_ui.py").exists()
    assert not (OPERATIONS / "navigation.py").exists()
    manifest = (FLEET / "__manifest__.py").read_text(encoding="utf-8")
    for name in ("operations_operation_views.xml", "operations_menus.xml"):
        assert f"operations/views/{name}" in manifest


# (b) The status is stored and follows the state ---------------------------------------------------

# Written out, not read from `STATUS_WORDS`: a changed mapping must fail the test.
EXPECTED_STATUS = {
    "requested": "Queued",
    "planning": "Queued",
    "queued": "Queued",
    "running": "Running",
    "verifying": "Running",
    "canceling": "Cancelling",
    "waiting_for_approval": "Waiting for approval",
    "needs_attention": "Needs attention",
    "failed": "Failed",
    "canceled": "Cancelled",
    "rejected": "Rejected",
    "succeeded": "Succeeded",
}
URL = "/api/v1/models/operations.operation/"


def make(world, user, state: str, key: str) -> Operation:
    operation = create(user, [{"type": "environment", "id": world.envs["A1-stg"].pk}], key)
    if state != operation.state:
        operation.state = state
        operation.save(update_fields=["state", "updated_at"])  # a save: the status follows
        track(operation, None)
    return operation


def test_the_status_choices_are_the_status_words():
    field = Operation._meta.get_field("status")
    assert [value for value, _ in field.flatchoices] == list(
        dict.fromkeys(EXPECTED_STATUS.values())
    )
    assert set(STATUS_WORDS) == set(EXPECTED_STATUS) == set(STATES)


@pytest.mark.django_db
def test_status_is_stored_and_recomputed_when_the_state_changes(world):  # noqa: F811
    admin = make_admin("status-admin")
    operation = make(world, admin, "requested", "status-start")
    stored = Operation.objects.values_list("status", flat=True)
    assert stored.get(pk=operation.pk) == "Queued"
    for state in STATES:
        operation.state = state
        operation.save(update_fields=["state", "updated_at"])
        track(operation, None)
        assert stored.get(pk=operation.pk) == EXPECTED_STATUS[state], state


@pytest.mark.django_db
def test_grouping_by_status_gives_the_groups_of_the_states_words(world):  # noqa: F811
    admin = make_admin("status-group-admin")
    for state in STATES:
        make(world, admin, state, f"group-{state}")
    data = api_as(admin).get(f"{URL}?group_by=status").json()
    assert {g["value"]: g["count"] for g in data["groups"]} == {
        "Queued": 3,
        "Running": 2,
        "Cancelling": 1,
        "Waiting for approval": 1,
        "Needs attention": 1,
        "Failed": 1,
        "Cancelled": 1,
        "Rejected": 1,
        "Succeeded": 1,
    }
    assert {g["label"] for g in data["groups"]} == set(EXPECTED_STATUS.values())
    row = api_as(admin).get(f"{URL}?status=Running").json()
    assert row["count"] == 2


# (c) Revise and Cancel follow the Python sets -----------------------------------------------------


@pytest.mark.django_db
def test_can_revise_and_can_cancel_equal_the_python_sets_for_every_state(world):  # noqa: F811
    admin = make_admin("can-admin")
    api = api_as(admin)
    for state in STATES:
        detail = api.get(f"{URL}{make(world, admin, state, f'can-{state}').pk}").json()
        assert detail["can_revise"] is (state in REVISABLE), state
        assert detail["can_cancel"] is (state in CANCELABLE), state
        assert detail["status"] == EXPECTED_STATUS[state]


@pytest.mark.django_db
def test_revise_and_cancel_hide_per_record_by_invisible_over_the_api_answers(world):  # noqa: F811
    """No second list of states: the button hides by `invisible` over `can_revise`/`can_cancel`,
    and the form the person is sent (trimmed) carries it, evaluated here as the web does."""
    admin = make_admin("hide-admin")
    api = api_as(admin)
    sent = api.get("/api/v1/views/operations.Operation").json()["form"]
    buttons = {n["key"]: n for n in walk_plain(sent) if n.get("key") in ("revise", "cancel")}
    for key, answer, allowed in (
        ("revise", "can_revise", REVISABLE),
        ("cancel", "can_cancel", CANCELABLE),
    ):
        assert buttons[key]["visible"] == ["!", [answer, "=", False]], key
        for state in ("requested", "waiting_for_approval", "running", "succeeded"):
            detail = api.get(f"{URL}{make(world, admin, state, f'hide-{key}-{state}').pk}").json()
            assert holds(parse(buttons[key]["visible"]), detail) is (state in allowed), (key, state)


# (d) Stored column choices follow the migration ---------------------------------------------------

MIGRATION = "base.accounts.migrations.0027_rename_fleet_operations_keys"
BEFORE = [("accounts", "0024_rename_external_ids")]
AFTER = [("accounts", "0027_rename_fleet_operations_keys")]
OLD = {
    "operations.list": ["summary", "status", "created", "zzz"],
    "hosts.list": ["created", "name"],  # another list: not ours
}
NEW = {
    "operations.list": ["summary", "status", "created_at", "zzz"],
    "hosts.list": ["created", "name"],
}


def stored() -> dict[str, list[str]]:
    return {row.view_key: row.columns for row in ColumnPreference.objects.all()}


def test_the_migration_table_is_the_list_part_of_the_rename_map():
    renames = load(RENAMES_FILE)["views"]
    table = import_module(MIGRATION).FLEET_OPERATIONS_RENAMES
    assert table == {view: keys for view, keys in renames.items() if view.endswith(".list")}


@pytest.mark.django_db(transaction=True)
def test_stored_columns_follow_the_rename_forward_and_back():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(BEFORE)
        user = make_user("renames-operations")
        for view_key, columns in OLD.items():
            ColumnPreference.objects.create(user=user, view_key=view_key, columns=columns)
        MigrationExecutor(connection).migrate(AFTER)
        assert stored() == NEW
        MigrationExecutor(connection).migrate(BEFORE)
        assert stored() == OLD
    finally:
        MigrationExecutor(connection).migrate(leaves)


# (f) The action type choices come from the registry -----------------------------------------------


def test_action_type_choices_and_group_labels_come_from_the_actions_registry(monkeypatch):
    from dataclasses import replace

    from fleet.operations import actions

    titles = {key: action.title for key, action in actions.ACTIONS.items()}
    field = Operation._meta.get_field("action_type")
    assert dict(field.flatchoices) == titles
    groups = {g.key: g for g in declarations()[MODEL].list.group_by}
    assert groups["action_type"].labels == titles
    monkeypatch.setitem(
        actions.ACTIONS, "x.new", replace(actions.ACTIONS["noop.echo"], title="New")
    )
    assert dict(field.flatchoices) == {**titles, "x.new": "New"}


# Lives here, not in base: base tests may not import fleet.
def test_operation_status_is_declared_on_the_operation_itself() -> None:
    from fleet.extensions import OperationFleet
    from fleet.operations.models import Operation

    computed = Operation._computed  # type: ignore[attr-defined]
    assert "status" in computed and computed["status"].owner == "fleet"
    assert not hasattr(OperationFleet, "compute_status")
