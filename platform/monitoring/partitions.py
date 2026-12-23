"""Partitions of the two sample tables: made ahead, rolled up, dropped whole (decision 0170, 10.2).

Raw rows have one partition per day, averages one per month. Retention is `DROP`, never a row
delete: nothing is left dead behind it. A closed day is rolled up to five-minute averages before
its partition goes, and a day that could not be rolled up is kept and reported. Run as the schema
owner (`scripts/monitoring_partitions.sh`): creating and dropping a partition needs it.
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from django.db import DatabaseError, connection, transaction

from base.configuration.models import Setting
from base.configuration.values import settings_value

RAW, AVERAGE = "monitoring_sample", "monitoring_sample_average"
DAYS_AHEAD, MONTHS_AHEAD = 3, 2
BUCKET = "5 minutes"
BOUNDS = "FOR VALUES FROM ('{start} 00:00:00+00') TO ('{end} 00:00:00+00')"
ROLL_UP = f"""
INSERT INTO {AVERAGE} (subject_kind, subject_id, bucket_at, layout, avg, min, max, n)
SELECT subject_kind, subject_id, bucket_at, layout,
       array_agg(a::real ORDER BY pos), array_agg(lo ORDER BY pos),
       array_agg(hi ORDER BY pos), array_agg(n::smallint ORDER BY pos)
FROM (
    SELECT subject_kind, subject_id, bucket_at, layout, pos,
           avg(val) AS a, min(val) AS lo, max(val) AS hi, count(val) AS n
    FROM (
        SELECT r.subject_kind, r.subject_id, r.layout, u.val, u.pos,
               date_bin(INTERVAL '{BUCKET}', r.received_at, TIMESTAMPTZ '2000-01-01 00:00+00')
                   AS bucket_at
        FROM {{partition}} r, LATERAL unnest(r.v) WITH ORDINALITY AS u(val, pos)
    ) unnested
    GROUP BY subject_kind, subject_id, bucket_at, layout, pos
) per_position
GROUP BY subject_kind, subject_id, bucket_at, layout
ON CONFLICT DO NOTHING
"""


@dataclass
class Result:
    """What one run did, as lines for the job's output."""

    lines: list[str] = field(default_factory=list)

    def say(self, line: str) -> None:
        self.lines.append(line)


def _execute(sql: str, *params: Any) -> list[tuple[object, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def _name(table: str, start: date, monthly: bool) -> str:
    return f"{table}_p{start:%Y%m}" if monthly else f"{table}_p{start:%Y%m%d}"


def existing(table: str) -> dict[date, str]:
    """Start date to partition name, for the dated partitions of `table`."""
    pattern = re.compile(rf"^{table}_p(\d{{6}})(\d{{2}})?$")
    found: dict[date, str] = {}
    for (name,) in _execute(
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "WHERE i.inhparent = %s::regclass",
        table,
    ):
        match = pattern.match(str(name))
        if match:
            ym, d = match.groups()
            found[date(int(ym[:4]), int(ym[4:]), int(d or 1))] = str(name)
    return found


def _create(table: str, start: date, end: date, monthly: bool, result: Result, dry: bool) -> None:
    name = _name(table, start, monthly)
    if start in existing(table):
        return
    waiting = _execute(
        f"SELECT count(*) FROM {table}_default WHERE "
        f"{'bucket_at' if monthly else 'received_at'} >= %s AND "
        f"{'bucket_at' if monthly else 'received_at'} < %s",
        datetime.combine(start, datetime.min.time(), UTC),
        datetime.combine(end, datetime.min.time(), UTC),
    )[0][0]
    if waiting:  # PostgreSQL refuses a partition over rows the default one holds
        result.say(f"cannot create {name}: {waiting} rows of it are in the default partition")
        return
    result.say(f"{'would create' if dry else 'create'} {name}")
    if not dry:
        _execute(f"CREATE TABLE {name} PARTITION OF {table} " + BOUNDS.format(start=start, end=end))
        _restrict(name)


def _restrict(name: str) -> None:
    """The runtime role inserts and selects, nothing else; a new partition starts with more."""
    _execute(
        "DO $$ BEGIN IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') THEN "
        f"REVOKE ALL ON {name} FROM shiso_app; GRANT SELECT, INSERT ON {name} TO shiso_app; "
        "END IF; END $$"
    )


def create_ahead(today: date, result: Result, dry: bool) -> None:
    for offset in range(DAYS_AHEAD + 1):
        day = today + timedelta(days=offset)
        _create(RAW, day, day + timedelta(days=1), False, result, dry)
    for offset in range(MONTHS_AHEAD + 1):
        month = _add_months(today, offset)
        _create(AVERAGE, month, _add_months(month, 1), True, result, dry)


def roll_up(today: date, result: Result, dry: bool) -> None:
    """Average each closed day that has rows and no averages yet. A day that fails is reported and
    left as it is, so `drop_old` keeps its partition."""
    for start, name in sorted(existing(RAW).items()):
        end = start + timedelta(days=1)
        if start >= today or not _execute(f"SELECT 1 FROM {name} LIMIT 1"):
            continue
        low, high = (datetime.combine(d, datetime.min.time(), UTC) for d in (start, end))
        if _execute(
            f"SELECT 1 FROM {AVERAGE} WHERE bucket_at >= %s AND bucket_at < %s LIMIT 1", low, high
        ):
            continue
        result.say(f"{'would roll up' if dry else 'roll up'} {start}")
        if dry:
            continue
        month = _month_start(start)
        _create(AVERAGE, month, _add_months(month, 1), True, result, dry)
        try:
            with transaction.atomic():
                _execute(ROLL_UP.format(partition=name))
        except DatabaseError as error:
            result.say(
                f"not rolled up {start}: {str(error).splitlines()[0]}; its partition is kept"
            )


def retention_days(key: str) -> int:
    """The retention setting held to its declared range: a stored value outside it (a direct
    edit past the form) would drop current data or overflow; the settings layer allows it."""
    setting = Setting.objects.get(key=key)
    return max(setting.minimum or 1, min(int(settings_value(key)), setting.maximum or 3650))


def drop_old(now: datetime, result: Result, dry: bool) -> None:
    raw_cutoff = (now - timedelta(days=retention_days("monitoring.raw_retention_days"))).date()
    for start, name in sorted(existing(RAW).items()):
        end = start + timedelta(days=1)
        if end > raw_cutoff:
            continue
        if _unrolled(start, name):
            result.say(f"kept {name}: not rolled up")
            continue
        result.say(f"{'would drop' if dry else 'drop'} {name}")
        if not dry:
            _execute(f"DROP TABLE {name}")
    average_cutoff = (
        now - timedelta(days=retention_days("monitoring.average_retention_days"))
    ).date()
    for start, name in sorted(existing(AVERAGE).items()):
        if _add_months(start, 1) <= average_cutoff:  # its newest day is past the limit
            result.say(f"{'would drop' if dry else 'drop'} {name}")
            if not dry:
                _execute(f"DROP TABLE {name}")


def _unrolled(start: date, name: str) -> bool:
    """A day with rows and no averages (the roll-up was skipped or failed)."""
    low, high = (
        datetime.combine(d, datetime.min.time(), UTC) for d in (start, start + timedelta(days=1))
    )
    has_rows = bool(_execute(f"SELECT 1 FROM {name} LIMIT 1"))
    return has_rows and not _execute(
        f"SELECT 1 FROM {AVERAGE} WHERE bucket_at >= %s AND bucket_at < %s LIMIT 1", low, high
    )


def default_rows() -> dict[str, int]:
    """Rows in each default partition: they should be none."""
    return {
        table: int(_execute(f"SELECT count(*) FROM {table}_default")[0][0])  # type: ignore[call-overload]
        for table in (RAW, AVERAGE)
    }


def run(now: datetime, *, dry_run: bool = False) -> Result:
    result = Result()
    today = now.astimezone(UTC).date()
    create_ahead(today, result, dry_run)
    roll_up(today, result, dry_run)
    drop_old(now.astimezone(UTC), result, dry_run)
    for table, count in default_rows().items():
        if count:
            result.say(
                f"{count} rows in the default partition of {table} (no partition for their day)"
            )
    return result
