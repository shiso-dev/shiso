"""Migration 0034 (P6): the permission records of `discover_hosts` and `view_logs` move to fleet."""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import ExternalId, RoleCapability

MOVED = import_module("base.accounts.migrations.0034_move_permission_records_to_fleet").MOVED
BEFORE = [("accounts", "0033_idempotency_own_key")]
AFTER = [("accounts", "0034_move_permission_records_to_fleet")]
UNRELATED = ("discovery", "accounts_rolecapability_administrator_adopt_inventory")


@pytest.mark.django_db(transaction=True)
def test_stored_external_ids_move_to_fleet_and_back_and_others_stay():
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        ExternalId.objects.all().delete()
        for name, old in MOVED.items():
            ExternalId.objects.create(module=old, name=name, model="x", res_id="1")
        ExternalId.objects.create(module=UNRELATED[0], name=UNRELATED[1], model="x", res_id="2")

        MigrationExecutor(connection).migrate(AFTER)
        assert set(ExternalId.objects.values_list("module", "name")) == {
            *(("fleet", name) for name in MOVED),
            UNRELATED,
        }

        MigrationExecutor(connection).migrate(BEFORE)
        assert set(ExternalId.objects.values_list("module", "name")) == {
            *((old, name) for name, old in MOVED.items()),
            UNRELATED,
        }
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
def test_an_upgrade_keeps_an_administrators_edited_grants():
    from base.view_engine.data_files import load_data

    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(leaves)
        load_data()
        keys = ("view_logs", "discover_hosts")
        RoleCapability.objects.filter(role__key="developer", capability__in=keys).update(
            level="all"
        )  # an administrator's edit
        grants = set(RoleCapability.objects.values_list("role__key", "capability", "level"))
        ids = ExternalId.objects.count()

        MigrationExecutor(connection).migrate(BEFORE)  # the pre-P6 ids
        MigrationExecutor(connection).migrate(leaves)
        load_data()

        assert set(RoleCapability.objects.values_list("role__key", "capability", "level")) == grants
        assert ExternalId.objects.count() == ids
        owners = ExternalId.objects.filter(
            name__startswith="accounts_rolecapability_", name__regex=r"_(view_logs|discover_hosts)$"
        ).values_list("module", flat=True)
        assert set(owners) == {"fleet"}
    finally:
        MigrationExecutor(connection).migrate(leaves)
