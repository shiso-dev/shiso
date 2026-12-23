"""Decision 0178 point 1: the 455-day retention defaults reach an installed database.

Data files are `noupdate`, so a row an earlier release created keeps default 365. A migration moves
that default to 455 where the administrator never chose a value, and leaves a chosen value alone.
"""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.configuration.models import Setting
from base.configuration.values import forget, settings_value

BEFORE = [("configuration", "0004_hard_ranges_and_clamp")]
KEYS = ["base.audit_retention_days", "fleet.operation_retention_days"]


@pytest.mark.django_db(transaction=True)
def test_an_installed_default_of_365_becomes_455_and_a_chosen_value_stays():
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        Setting.objects.filter(key__in=KEYS).update(default="365", minimum=90, value=None)
        Setting.objects.filter(key=KEYS[1]).update(value="400")

        MigrationExecutor(connection).migrate(leaves)
        forget()

        audit, operations = (Setting.objects.get(key=key) for key in KEYS)
        assert (audit.default, audit.value) == ("455", None)
        assert settings_value(KEYS[0]) == 455
        assert (operations.default, operations.value) == ("455", "400")
        assert settings_value(KEYS[1]) == 400
        assert operations.minimum == 365
    finally:
        MigrationExecutor(connection).migrate(leaves)
