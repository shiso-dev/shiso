"""Decision 0187, point 4: the migration that brings the hard ranges to an installed database.

Data files are `noupdate`, so rows that already exist keep their old floor and ceiling. A migration
(the newest one of the `configuration` app) sets floor and ceiling on those rows and clamps every
stored value that lies outside them. Each clamp is one `setting.changed` audit event whose detail
holds the key, the old and the new value. Values that were fine, and values never changed, are not
touched and write no event.
"""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.m02_world import ensure_roles

BEFORE = [("configuration", "0003_rescan_key_moves_to_discovery")]
FROZEN = import_module("base.configuration.migrations.0004_hard_ranges_and_clamp")

# key -> (stored before the upgrade, what the upgrade must leave)
CLAMPED = {
    "base.mfa_trust_days": ("999999999", "36500"),
    "base.password_min_length": ("1", "8"),
    "base.login_failed_attempts": ("5000", "100"),
    "base.audit_retention_days": ("30", "365"),
    "base.export_row_limit": ("99999999999", "1000000"),
    "fleet.approval_valid_hours": ("99999999", "876000"),
}
UNTOUCHED = {"base.list_page_size": "50", "base.error_retention_days": "45"}


def as_installed_before() -> None:
    """The rows as an earlier release left them: floor 1, no ceiling.

    Only the rows that release had; a setting added later arrives with its range from its data file.
    """
    Setting.objects.filter(key__in=FROZEN.RANGES).update(floor=1, ceiling=None)


@pytest.mark.django_db(transaction=True)
def test_stored_values_outside_the_hard_range_are_clamped_with_one_audit_event_each():
    ensure_roles()
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        as_installed_before()
        for key, (stored, _) in CLAMPED.items():
            Setting.objects.filter(key=key).update(value=stored)
        for key, stored in UNTOUCHED.items():
            Setting.objects.filter(key=key).update(value=stored)
        before_events = AuditEvent.objects.filter(action="setting.changed").count()

        MigrationExecutor(connection).migrate(leaves)
        forget()

        for key, (stored, expected) in CLAMPED.items():
            assert Setting.objects.get(key=key).value == expected, key
            events = [
                e
                for e in AuditEvent.objects.filter(action="setting.changed")
                if e.detail.get("key") == key
            ]
            assert len(events) == 1, f"{key}: one audit event per clamp"
            assert (events[0].detail["old"], events[0].detail["new"]) == (stored, expected)
        for key, stored in UNTOUCHED.items():
            assert Setting.objects.get(key=key).value == stored
        written = AuditEvent.objects.filter(action="setting.changed").count() - before_events
        assert written == len(CLAMPED)
        assert settings_value("base.mfa_trust_days") == 36500  # every setting reads again
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
def test_the_migration_sets_the_hard_range_on_rows_that_already_exist():
    ensure_roles()
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        as_installed_before()
        MigrationExecutor(connection).migrate(leaves)
        assert Setting.objects.get(key="base.password_min_length").floor == 8
        assert Setting.objects.get(key="base.audit_retention_days").floor == 365
        assert Setting.objects.get(key="base.login_failed_attempts").ceiling == 100
        assert Setting.objects.get(key="base.mfa_trust_days").ceiling == 36500
        assert not Setting.objects.filter(type="int", ceiling__isnull=True)
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("stored", ["", "developer", " , "])
def test_a_stored_two_step_role_list_without_the_administrator_gets_it_back(stored):
    ensure_roles()
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        as_installed_before()
        Setting.objects.filter(key="base.mfa_required_roles").update(value=stored)
        # 0010 asks everyone, whatever was typed; 0004 is the one this test is about
        MigrationExecutor(connection).migrate([("configuration", "0004_hard_ranges_and_clamp")])
        row = Setting.objects.filter(key="base.mfa_required_roles")
        roles = [r.strip() for r in (row.values_list("value", flat=True).get() or "").split(",")]
        assert "administrator" in roles
        events = [
            e
            for e in AuditEvent.objects.filter(action="setting.changed")
            if e.detail.get("key") == "base.mfa_required_roles"
        ]
        assert len(events) == 1 and events[0].detail["old"] == stored
    finally:
        MigrationExecutor(connection).migrate(leaves)
