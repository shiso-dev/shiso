"""The chart reads five-minute averages wherever single measurements are gone, whatever the keep
period is now or was before; a value never counts twice and a gap stays a gap."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from base.configuration import values
from base.configuration.models import Setting
from monitoring import catalogue, series
from monitoring.models.metric import SubjectKind

from .monitoring_helpers import AVERAGE, query, run_partitions

pytestmark = pytest.mark.django_db

SUBJECT = uuid.UUID(int=77)
NOW = datetime.now(UTC).replace(second=0, microsecond=0)
TODAY = NOW.replace(hour=0, minute=0)
TARGET = series.Target(SubjectKind.HOST, [SUBJECT], 0)


def keep_single_measurements(days: int) -> None:
    Setting.objects.filter(key="monitoring.raw_retention_days").update(value=str(days))
    values.forget()


def raw(when: datetime, value: float) -> None:
    query(
        "INSERT INTO monitoring_sample (subject_kind, subject_id, received_at, agent_at, layout, v)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        int(SubjectKind.HOST), str(SUBJECT), when, when, catalogue.LAYOUT, [value],
    )  # fmt: skip


def average(when: datetime, value: float, n: int = 5) -> None:
    query(
        f"INSERT INTO {AVERAGE} (subject_kind, subject_id, bucket_at, layout, avg, min, max, n) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        int(SubjectKind.HOST), str(SUBJECT), when, catalogue.LAYOUT, [value], [value], [value], [n],
    )  # fmt: skip


def chart(span: str) -> list[tuple[datetime, Any]]:
    points = series.points(TARGET, series.RANGES[span], NOW)
    return [(datetime.fromisoformat(p["at"]), p["value"]) for p in points]


@pytest.fixture(autouse=True)
def _partitions():
    for days in (95, 60, 30, 0):
        run_partitions(NOW - timedelta(days=days))


def test_a_longer_keep_period_leaves_no_empty_stretch():
    """Single measurements were kept for 3 days, then the person sets 30."""
    for hours in range(4 * 24, 60 * 24, 6):
        average(TODAY - timedelta(hours=hours), 20)
    for hours in range(0, 3 * 24, 6):
        raw(TODAY - timedelta(hours=hours), 40)
    keep_single_measurements(30)
    found = {
        (TODAY - at).days: value for at, value in chart("90d") if at < TODAY and value is not None
    }
    assert {day for day in range(5, 58) if day not in found} == set()
    assert set(found.values()) <= {20, 40}


def test_a_shorter_keep_period_still_draws_what_is_there():
    """The clean-up has not run yet: the single measurements are still the finer ones."""
    raw(TODAY - timedelta(days=5) + timedelta(hours=1), 40)
    keep_single_measurements(1)
    assert {v for _, v in chart("7d") if v is not None} == {40}


@pytest.mark.parametrize("kept", [1, 7, 30])
def test_a_value_that_exists_as_both_counts_once_and_a_gap_stays_a_gap(kept):
    keep_single_measurements(kept)
    day = TODAY - timedelta(days=3)
    raw(day + timedelta(hours=2), 10)
    average(day + timedelta(hours=2), 1000)  # the closed day was averaged, its rows are still kept
    average(day + timedelta(hours=9), 1000)  # what no single measurement shows is not drawn
    assert [v for _, v in chart("7d") if v is not None] == [10]


def test_a_point_over_both_kinds_weighs_every_measurement_the_same():
    bucket = series.bucket_for(series.RANGES["90d"])
    origin = datetime(2000, 1, 1, tzinfo=UTC)
    midnight = next(
        at
        for days in range(20, 40)
        if timedelta(hours=1) < ((at := TODAY - timedelta(days=days)) - origin) % bucket
        and ((at - origin) % bucket) < bucket - timedelta(hours=1)
    )
    average(midnight - timedelta(minutes=5), 50, n=1)
    for minutes in (1, 2, 3):
        raw(midnight + timedelta(minutes=minutes), 10)
    assert [v for _, v in chart("90d") if v is not None] == [20]


def test_a_day_that_could_not_be_averaged_hides_no_later_day():
    """The clean-up keeps such a day and drops the days after it: they are drawn from averages."""
    kept, dropped, recent = (TODAY - timedelta(days=days) for days in (20, 15, 2))
    raw(kept + timedelta(hours=12), 10)
    average(dropped + timedelta(hours=12), 20)
    raw(recent + timedelta(hours=12), 30)
    average(recent + timedelta(hours=12), 1000)
    assert [v for _, v in chart("90d") if v is not None] == [10, 20, 30]


def test_averages_alone_are_drawn_up_to_now():
    """A server whose single measurements are all gone, today's included."""
    average(TODAY - timedelta(days=85), 10)
    average(NOW - timedelta(minutes=10), 20)
    assert [v for _, v in chart("90d") if v is not None] == [10, 20]
