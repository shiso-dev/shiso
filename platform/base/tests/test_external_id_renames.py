"""Stored external IDs follow the record renames of decision 0165."""

from importlib import import_module

import pytest
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import ExternalId
from base.view_engine import data_files, xml_views

MIGRATION = "base.accounts.migrations.0024_rename_external_ids"
BEFORE = [("accounts", "0023_rename_fleet_agents_keys")]
AFTER = [("accounts", "0024_rename_external_ids")]
LOADED = [("base", "role_administrator"), ("fleet", "event_agent_enrolled")]


def test_the_table_names_every_data_record_the_files_now_load():
    table = import_module(MIGRATION).EXTERNAL_ID_RENAMES
    in_files = {
        (module.name, el.get("id"))
        for module in settings.SHISO_MODULES
        for rel, path in xml_views.data_files(module)
        for el, _ in data_files.walk(xml_views.parse(module, rel, path))
    }
    # a record that moved to another module later (0029) is now loaded by that module
    moved = import_module("base.accounts.migrations.0029_move_permission_external_ids").MOVED
    moved = {
        **moved,
        **import_module("base.accounts.migrations.0031_move_view_logs_external_ids").MOVED,
    }
    # P6 (0034): permission records moved on to fleet
    to_fleet = import_module("base.accounts.migrations.0034_move_permission_records_to_fleet").MOVED
    moved = {**moved, **dict.fromkeys((n for n in to_fleet if n.startswith("accounts_")), "fleet")}
    table = {
        m: {
            old: new
            for old, new in names.items()
            if new not in to_fleet and not (m == "base" and new in moved)
        }
        for m, names in table.items()
    }
    # a record added after the rename (a new module's data) is not in the table of old names
    assert {(m, new) for m, names in table.items() for new in names.values()} <= in_files
    assert {(module, name) for name, module in moved.items()} <= in_files
    assert all(old != new for names in table.values() for old, new in names.items())


@pytest.mark.django_db(transaction=True)
def test_stored_external_ids_are_renamed_forward_and_back_and_others_are_left_alone():
    table = import_module(MIGRATION).EXTERNAL_ID_RENAMES
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        ExternalId.objects.all().delete()
        for module, name in [*LOADED, ("aud", "role_auditor")]:
            ExternalId.objects.create(module=module, name=name, model="x", res_id="1")

        MigrationExecutor(connection).migrate(AFTER)
        names = set(ExternalId.objects.values_list("module", "name"))
        assert names == {
            ("base", table["base"]["role_administrator"]),
            ("fleet", table["fleet"]["event_agent_enrolled"]),
            ("aud", "role_auditor"),  # another module's id: not ours
        }

        MigrationExecutor(connection).migrate(BEFORE)
        assert set(ExternalId.objects.values_list("module", "name")) == {
            *LOADED,
            ("aud", "role_auditor"),
        }
    finally:
        MigrationExecutor(connection).migrate(leaves)
