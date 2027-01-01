"""Values that cannot work are refused: a clock difference below a minute (clocks are compared by
the minute) and a task that ends before a server can start it, or lives longer than SHISO waits.
An installed SHISO gets the limits by a migration, which moves a stored value to the nearest one."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.audit.models import AuditEvent
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.invitations_grants_helpers import make_user
from base.tests.m02_world import ensure_roles

CLOCK, TASK = "monitoring.clock_skew_seconds", "fleet.task_ttl_seconds"
BEFORE = [("configuration", "0006_operations_kept_a_year")]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "refused", "accepted"),
    [(CLOCK, "59", "60"), (TASK, "59", "60"), (TASK, "14401", "14400")],
)
def test_a_value_that_cannot_work_is_refused(key, refused, accepted):
    row = Setting.objects.get(key=key)
    with pytest.raises(ValueError, match=rf"at (least|most) {int(accepted):,}"):
        services.change(make_user("changer"), row, refused)
    services.change(make_user("changer2"), row, accepted)
    assert settings_value(key) == int(accepted)


@pytest.mark.django_db
def test_the_suggested_range_of_the_clock_starts_where_it_works():
    row = Setting.objects.get(key=CLOCK)
    assert (row.minimum, row.floor, row.maximum, row.ceiling) == (60, 60, 86_400, 86_400)
    task = Setting.objects.get(key=TASK)
    assert (task.minimum, task.floor, task.maximum, task.ceiling) == (120, 60, 3600, 14_400)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("key", "stored", "left"),
    [
        (CLOCK, "10", "60"),
        (CLOCK, "7200", "7200"),
        (TASK, "5", "60"),
        (TASK, "86400", "14400"),
        (TASK, "86_400", "14400"),  # stored as it was typed: a whole number too
        (TASK, "900", "900"),
        (TASK, None, None),
    ],
)
def test_an_upgrade_sets_the_limits_and_moves_a_value_outside_with_one_event(key, stored, left):
    ensure_roles()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(BEFORE)
        Setting.objects.filter(key__in=[CLOCK, TASK]).update(floor=1, ceiling=86_400)
        Setting.objects.filter(key=CLOCK).update(minimum=1)
        Setting.objects.filter(key=key).update(value=stored)
        MigrationExecutor(connection).migrate(leaves)
        forget()
        clock, task = Setting.objects.get(key=CLOCK), Setting.objects.get(key=TASK)
        assert (clock.minimum, clock.floor, clock.ceiling) == (60, 60, 86_400)
        assert (task.minimum, task.floor, task.ceiling) == (120, 60, 14_400)
        assert Setting.objects.get(key=key).value == left
        details = [
            e.detail
            for e in AuditEvent.objects.filter(action="setting.changed")
            if e.detail["key"] == key
        ]
        moved = [{"key": key, "old": stored, "new": left}] if left != stored else []
        assert details == moved
    finally:
        MigrationExecutor(connection).migrate(leaves)
