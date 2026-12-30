"""`agents.Host` screens and the Servers menu on XML (MOD2 part 2b-views, decision 0161).

(a) the XML-built declarations and menu equal the snapshots taken from the Python declarations,
after the rename map, with the `discovery` view parts applied; (b) stored column choices follow
the migration, both ways; (c) the Python screens are gone.
"""

import os
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import ColumnPreference
from base.tests.access_snapshot import people
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_user
from base.tests.tenancy_snapshot import by_entry, dump, entries, renamed
from base.view_engine.registry import declarations

from .agents_snapshot import (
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
AGENTS = FLEET / "agents"


def without_the_yes(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: without_the_yes(v) for k, v in node.items()}
    if not isinstance(node, list):
        return node
    added = ("agent_permissions", "allow_operations")
    return [
        without_the_yes(item)
        for item in node
        if not (isinstance(item, dict) and item.get("key") in added)
    ]


def test_the_views_equal_the_snapshot_after_the_rename_map():
    if WRITE:
        VIEWS_FILE.write_text(dump(views_snapshot(declarations())), encoding="utf-8")
        return
    renames = load(RENAMES_FILE)
    expected, used = renamed(load(VIEWS_FILE), renames)
    # `verbs` is now read from the model API, which also has the `enrollment-tokens` action that
    # no button names, and `scan`, a button of discovery (the same difference as `accounts.User`).
    expected[MODEL]["verbs"] = ["edit", "enrollment-tokens", "revoke", "scan"]
    # `states` is gone (decision 0169, point 7): Revoke hides by `invisible` over the `state`.
    revoke = next(n for n in dicts(expected[MODEL]["form"]) if n.get("key") == "revoke")
    revoke["visible"] = ["!", ["state", "not in", ["enrolled", "pending"]]]
    # A server not yet enrolled reads the same word everywhere, the filter included.
    next(n for n in dicts(expected[MODEL]) if n.get("key") == "pending")["label"] = (
        "Waiting to enrol"
    )
    # A server's own page also carries its own values of settings.
    expected[MODEL]["detail_serializer"] = "fleet.agents.api.HostDetailSerializer"
    # The server's yes came after the XML move (`server_config`): tests/test_server_setup_screens.
    expected[MODEL]["verbs"].append("allow_operations")
    assert dump(without_the_yes(views_snapshot(declarations()))) == dump(expected)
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


def test_the_python_screens_are_gone_and_the_file_is_listed():
    # The Servers menu stays in `navigation.py`: the group `servers` is shared with `discovery`'s
    # Python navigation, so both move together in part 2c (reported to the overseer).
    assert not (AGENTS / "views_ui.py").exists()
    assert "agents/views/agents_host_views.xml" in (FLEET / "__manifest__.py").read_text(
        encoding="utf-8"
    )


# (b) Stored column choices ----------------------------------------------------------------------

MIGRATION = "base.accounts.migrations.0023_rename_fleet_agents_keys"
BEFORE = [("accounts", "0022_proxy_invitation_service_account")]
AFTER = [("accounts", "0023_rename_fleet_agents_keys")]
OLD = {
    "hosts.list": ["name", "client", "state", "heartbeat", "resources", "zzz"],
    "clients.list": ["name", "client"],  # another list: not ours
}
NEW = {
    "hosts.list": ["name", "client_name", "state_label", "last_heartbeat", "resource_count", "zzz"],
    "clients.list": ["name", "client"],
}


def stored() -> dict[str, list[str]]:
    return {row.view_key: row.columns for row in ColumnPreference.objects.all()}


def test_the_migration_table_is_the_list_part_of_the_rename_map():
    renames = load(RENAMES_FILE)["views"]
    table = import_module(MIGRATION).FLEET_AGENTS_RENAMES
    assert table == {view: keys for view, keys in renames.items() if view.endswith(".list")}


@pytest.mark.django_db(transaction=True)
def test_stored_columns_follow_the_rename_forward_and_back():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(BEFORE)
        user = make_user("renames-agents")
        for view_key, columns in OLD.items():
            ColumnPreference.objects.create(user=user, view_key=view_key, columns=columns)
        MigrationExecutor(connection).migrate(AFTER)
        assert stored() == NEW
        MigrationExecutor(connection).migrate(BEFORE)
        assert stored() == OLD
    finally:
        MigrationExecutor(connection).migrate(leaves)


# (d) An empty group is labelled "No <field label>", generated ------------------------------------


def test_an_empty_group_is_labelled_no_field_label_when_the_field_can_be_blank():
    from base.tenancy.models import Environment
    from base.view_engine import xml_views

    models = xml_views.load().models
    groups = {g.key: g for g in models["agents.Host"].list.group_by}
    assert groups["location"].labels == {"": "No location"}
    assert groups["provider"].labels == {"": "No provider"}
    assert "" not in groups["client"].labels  # a client's name is shown, not generated
    kind = {g.key: g for g in models["tenancy.Environment"].list.group_by}["kind"]
    assert "" not in kind.labels  # a required choice: no empty group
    assert not Environment._meta.get_field("kind").blank


def dicts(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from dicts(item)
