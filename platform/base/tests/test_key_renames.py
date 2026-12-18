"""Stored column choices follow the node renames of MOD2 part 1a2 (decision 0161, point 15)."""

import json
from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import ColumnPreference, SavedFilter
from base.tests.invitations_grants_helpers import make_user
from base.tests.tenancy_snapshot import DATA

MIGRATION = "base.accounts.migrations.0019_rename_tenancy_keys"
BEFORE = [("accounts", "0018_trusted_browser")]
AFTER = [("accounts", "0019_rename_tenancy_keys")]
OLD = {
    "clients.list": ["name", "projects", "environments"],
    "environments.list": ["name", "project", "client", "kind"],
    "projects.list": ["client", "zzz"],  # an unknown key stays
    "agents.Host": ["projects"],  # another list: not ours
}
NEW = {
    "clients.list": ["name", "project_count", "environment_count"],
    "environments.list": ["name", "project_name", "client_name", "kind"],
    "projects.list": ["client_name", "zzz"],
    "agents.Host": ["projects"],
}


def test_the_migration_table_is_the_list_part_of_the_tenancy_rename_map():
    renames = json.loads((DATA / "tenancy_renames.json").read_text(encoding="utf-8"))["views"]
    table = import_module(MIGRATION).TENANCY_RENAMES
    assert table == {view: keys for view, keys in renames.items() if view.endswith(".list")}


def stored() -> dict[str, list[str]]:
    return {row.view_key: row.columns for row in ColumnPreference.objects.all()}


@pytest.mark.django_db(transaction=True)
def test_stored_columns_are_rewritten_forward_and_back_and_other_rows_are_left_alone():
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        user = make_user("renames")
        for view_key, columns in OLD.items():
            ColumnPreference.objects.create(user=user, view_key=view_key, columns=columns)
        saved = SavedFilter.objects.create(
            owner=user,
            name="Live",
            model="tenancy.Environment",
            presets=["production"],
            group_by="project",
            search_field="name",
            domain=[["kind", "=", "production"]],
        )
        before = SavedFilter.objects.filter(pk=saved.pk).values().get()

        MigrationExecutor(connection).migrate(AFTER)
        assert stored() == NEW
        assert SavedFilter.objects.filter(pk=saved.pk).values().get() == before

        MigrationExecutor(connection).migrate(BEFORE)
        assert stored() == OLD
    finally:
        MigrationExecutor(connection).migrate(leaves)


ACCOUNTS_MIGRATION = "base.accounts.migrations.0021_rename_accounts_keys"
ACCOUNTS_BEFORE = [("accounts", "0020_externalid")]
ACCOUNTS_AFTER = [("accounts", "0021_rename_accounts_keys")]
ACCOUNTS_OLD = {
    "people.list": ["name", "email", "zzz"],  # an unknown key stays
    "roles.list": ["name", "discover", "adopt", "add"],
    "clients.list": ["name"],  # another list: not ours
}
ACCOUNTS_NEW = {
    "people.list": ["display_name", "email", "zzz"],
    "roles.list": ["name", "discover_hosts_label", "adopt_inventory_label", "add_servers_label"],
    "clients.list": ["name"],
}


def test_the_accounts_migration_table_is_the_list_part_of_the_accounts_rename_map():
    renames = json.loads((DATA / "accounts_renames.json").read_text(encoding="utf-8"))["views"]
    table = import_module(ACCOUNTS_MIGRATION).ACCOUNTS_RENAMES
    assert table == {view: keys for view, keys in renames.items() if view.endswith(".list")}


@pytest.mark.django_db(transaction=True)
def test_accounts_columns_are_rewritten_forward_and_back_and_other_rows_are_left_alone():
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(ACCOUNTS_BEFORE)
        user = make_user("renames-accounts")
        for view_key, columns in ACCOUNTS_OLD.items():
            ColumnPreference.objects.create(user=user, view_key=view_key, columns=columns)

        MigrationExecutor(connection).migrate(ACCOUNTS_AFTER)
        assert stored() == ACCOUNTS_NEW

        MigrationExecutor(connection).migrate(ACCOUNTS_BEFORE)
        assert stored() == ACCOUNTS_OLD
    finally:
        MigrationExecutor(connection).migrate(leaves)
