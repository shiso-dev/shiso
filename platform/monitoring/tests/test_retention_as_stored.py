"""A keep period of samples counts as it was saved, also above the suggested 3650 days: the
suggestion only warns."""

from datetime import UTC, datetime, timedelta

import pytest

from base.configuration import values
from base.configuration.models import Setting

from .monitoring_helpers import AVERAGE, RAW, has_partition, run_partitions

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 17, 3, tzinfo=UTC)


@pytest.mark.parametrize(
    ("key", "table", "months"),
    [
        ("monitoring.raw_retention_days", RAW, False),
        ("monitoring.average_retention_days", AVERAGE, True),
    ],
)
def test_a_period_above_the_suggestion_is_used_as_it_is(key, table, months):
    inside, outside = NOW - timedelta(days=3800), NOW - timedelta(days=4100)
    for day in (outside, inside):
        Setting.objects.filter(key=key).update(value="36500")
        values.forget()
        run_partitions(day)
    Setting.objects.filter(key=key).update(value="4000")
    values.forget()
    run_partitions(NOW)
    assert has_partition(table, inside, months=months)
    assert not has_partition(table, outside, months=months)
