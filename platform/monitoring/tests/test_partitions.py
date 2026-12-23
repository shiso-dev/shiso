# ruff: noqa: E501
"""M06-2 (b) and (c): partitions ahead, roll-up before the drop, drop and never delete, and the
runtime role that may only insert and select."""

import os
import re
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import psycopg
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.audit.models import AuditEvent
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.db_roles_helpers import _manage
from base.tests.invitations_grants_helpers import make_user

from .monitoring_helpers import (
    AVERAGE,
    RAW,
    UTC,
    bound,
    has_partition,
    put,
    put_average,
    query,
    rows,
    run_partitions,
)  # fmt: skip

pytestmark = pytest.mark.django_db

T = datetime(2026, 12, 17, 3, 0, 0, tzinfo=UTC)
SUBJECT = "11111111-1111-1111-1111-111111111111"


def day(offset: int, hour: int = 0, minute: int = 0) -> datetime:
    return (T + timedelta(days=offset)).replace(hour=hour, minute=minute)


def averages(where: str = "true") -> list[dict[str, Any]]:
    return rows(AVERAGE, where)


def test_the_retention_settings_are_the_owner_s_numbers():
    assert settings_value("monitoring.raw_retention_days") == 7
    assert settings_value("monitoring.average_retention_days") == 90


def test_the_next_three_days_and_two_months_are_created():
    run_partitions(T)
    for ahead in (1, 2, 3):
        assert has_partition(RAW, day(ahead))
    assert not has_partition(RAW, day(5))
    assert has_partition(AVERAGE, datetime(2027, 1, 1, tzinfo=UTC), months=True)
    assert has_partition(AVERAGE, datetime(2027, 2, 1, tzinfo=UTC), months=True)
    assert not has_partition(AVERAGE, datetime(2027, 4, 1, tzinfo=UTC), months=True)


def test_a_closed_day_rolls_up_to_five_minute_averages_with_gaps_not_counted():
    run_partitions(day(-1))
    put(day(-1, 0, 0), [10, None, 5], SUBJECT)
    put(day(-1, 0, 1), [20, None, 7], SUBJECT)
    put(day(-1, 0, 4), [30, None, None], SUBJECT)
    put(day(-1, 0, 5), [1, 2, 3], SUBJECT)
    run_partitions(T)
    first, second = averages(f"subject_id = '{SUBJECT}'")
    assert first["bucket_at"] == day(-1, 0, 0) and second["bucket_at"] == day(-1, 0, 5)
    assert first["layout"] == 1
    assert first["avg"] == [20.0, None, 6.0]  # a NULL position is not counted, never a zero
    assert first["min"] == [10.0, None, 5.0] and first["max"] == [30.0, None, 7.0]
    assert first["n"] == [3, 0, 2]
    assert second["avg"] == [1.0, 2.0, 3.0] and second["n"] == [1, 1, 1]


def test_the_roll_up_runs_twice_with_the_same_result():
    run_partitions(day(-1))
    put(day(-1, 0, 0), [10, None, 5], SUBJECT)
    put(day(-1, 0, 2), [20, 4, 7], SUBJECT)
    run_partitions(T)
    once = averages()
    run_partitions(T)
    assert averages() == once and len(once) == 1


def test_the_roll_up_comes_before_the_drop_and_only_old_days_go():
    run_partitions(day(-10))
    run_partitions(day(-3))
    put(day(-10, 6, 0), [10], SUBJECT)
    put(day(-3, 6, 0), [30], SUBJECT)
    run_partitions(T)
    assert not has_partition(RAW, day(-10))  # past raw_retention_days: gone
    assert has_partition(RAW, day(-3))  # inside it: kept
    got = {r["bucket_at"]: r["avg"] for r in averages(f"subject_id = '{SUBJECT}'")}
    assert got == {day(-10, 6, 0): [10.0], day(-3, 6, 0): [30.0]}  # both rolled up, old one first
    assert query(f"SELECT count(*) FROM {RAW} WHERE received_at < %s", day(-7))[0][0] == 0


def test_a_day_that_could_not_be_rolled_up_is_not_dropped_and_the_result_says_so():
    run_partitions(day(-10))
    put(day(-10, 6, 0), [10], SUBJECT)
    put(day(-9, 6, 0), [20], SUBJECT)
    query(
        "CREATE FUNCTION m062_refuse() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NEW.bucket_at < '2026-12-08' THEN RAISE EXCEPTION 'refused'; END IF; "
        "RETURN NEW; END $$"
    )
    query(
        f"CREATE TRIGGER m062_refuse BEFORE INSERT ON {AVERAGE} "
        "FOR EACH ROW EXECUTE FUNCTION m062_refuse()"
    )
    out = run_partitions(T)
    assert has_partition(RAW, day(-10))  # not rolled up, so kept
    assert not has_partition(RAW, day(-9))  # the other day was fine
    assert "2026-12-07" in out and "roll" in out.lower()


def test_a_month_of_averages_goes_when_its_newest_day_is_past_the_average_retention():
    run_partitions(datetime(2026, 8, 15, tzinfo=UTC))
    put_average(datetime(2026, 8, 15, 12, tzinfo=UTC), SUBJECT)
    run_partitions(datetime(2026, 9, 10, tzinfo=UTC))
    put_average(datetime(2026, 9, 10, 12, tzinfo=UTC), SUBJECT)
    assert all(bound(r["part"]) != "DEFAULT" for r in averages())
    run_partitions(T)  # 90 days back is 2026-09-18: August ended before it, September ends after
    assert not has_partition(AVERAGE, datetime(2026, 8, 1, tzinfo=UTC), months=True)
    assert has_partition(AVERAGE, datetime(2026, 9, 1, tzinfo=UTC), months=True)


def dead_tuples() -> dict[str, int]:
    found = query(
        "SELECT relname, n_dead_tup FROM pg_stat_user_tables WHERE relname ~ '^monitoring_sample'"
    )
    return {name: int(count) for name, count in found}


def test_pruning_drops_partitions_and_never_deletes_rows():
    run_partitions(day(-10))
    run_partitions(datetime(2026, 8, 15, tzinfo=UTC))
    put(day(-10, 6, 0), [10], SUBJECT)
    put_average(datetime(2026, 8, 15, 12, tzinfo=UTC), SUBJECT)
    dead_before = dead_tuples()
    with CaptureQueriesContext(connection) as captured:
        run_partitions(T)
    sql = [q["sql"] for q in captured.captured_queries]
    assert any(re.search(r"\bDROP\b|shiso_prune_drop_partition", s, re.I) for s in sql)
    assert not [s for s in sql if re.search(r"\b(DELETE|TRUNCATE)\b", s, re.I)]
    # other tests' rolled-back rows leave dead tuples in this database: only a growth counts
    grown = {t: n for t, n in dead_tuples().items() if n > dead_before.get(t, 0)}
    assert grown == {}


def test_the_command_has_its_owner_script():
    script = Path(__file__).resolve().parents[3] / "scripts" / "monitoring_partitions.sh"
    assert script.is_file() and "shiso_migrate" in script.read_text()


def test_the_runtime_role_may_insert_and_select_and_nothing_else_not_even_on_a_partition():
    owner = {
        "SHISO_DB_USER": "shiso_migrate",
        "SHISO_DB_PASSWORD": os.environ["SHISO_MIGRATE_DB_PASSWORD"],
    }
    proc = _manage("migrate", **owner)
    assert proc.returncode == 0, proc.stderr
    proc = _manage("monitoring_partitions", **owner)
    assert proc.returncode == 0, proc.stderr
    refused = _manage("monitoring_partitions", SHISO_DB_USER="shiso_app")
    assert refused.returncode != 0 and "scripts/monitoring_partitions.sh" in refused.stderr
    with psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=os.environ["SHISO_DB_NAME"],
        user="shiso_app",
        password=os.environ["SHISO_DB_PASSWORD"],
        autocommit=True,
    ) as app:
        app.execute(
            f"INSERT INTO {RAW} (subject_kind, subject_id, received_at, agent_at, layout, v) "
            "VALUES (1, %s, date_trunc('day', now()) + interval '1 minute', now(), 1, '{1}') "
            "ON CONFLICT DO NOTHING",
            [SUBJECT],
        )
        app.execute(
            f"INSERT INTO {AVERAGE} (subject_kind, subject_id, bucket_at, layout, avg, min, max, n) "
            "VALUES (1, %s, date_trunc('day', now()) + interval '1 minute', 1, '{1}', '{1}', '{1}', '{1}') "
            "ON CONFLICT DO NOTHING",
            [SUBJECT],
        )
        for table in (RAW, AVERAGE):
            counted = app.execute(f"SELECT count(*) FROM {table}").fetchone()
            assert counted is not None and counted[0] >= 1
            found = app.execute(
                "SELECT c.oid::regclass::text FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "WHERE i.inhparent = %s::regclass LIMIT 1",
                [table],
            ).fetchone()
            assert found is not None
            for target in (table, found[0]):
                for sql in (
                    f"UPDATE {target} SET layout = 1",
                    f"DELETE FROM {target} WHERE false",
                    f"TRUNCATE {target}",
                    f"DROP TABLE {target}",
                ):
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        app.execute(sql)


def test_a_dry_run_drops_nothing():
    run_partitions(day(-10))
    put(day(-10, 6, 0), [10], SUBJECT)
    out = StringIO()
    call_command("monitoring_partitions", "--now", T.isoformat(), "--dry-run", stdout=out)
    assert has_partition(RAW, day(-10)) and rows(RAW, f"subject_id = '{SUBJECT}'")


KEYS = ["monitoring.raw_retention_days", "monitoring.average_retention_days"]


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("raw", ["0", "-5", "beyond the ceiling"])
def test_a_retention_outside_the_hard_range_cannot_be_saved(key, raw):
    setting = Setting.objects.get(key=key)
    assert setting.minimum == 1 and setting.maximum == 3650  # the suggested range (a warning only)
    assert setting.ceiling is not None  # the hard limit
    if raw == "beyond the ceiling":
        raw = str(setting.ceiling + 1)
    with pytest.raises(ValueError):  # noqa: PT011
        configuration.change(make_user("admin"), setting, raw)
    setting.refresh_from_db()
    assert setting.value is None  # nothing was stored


@pytest.mark.parametrize("key", KEYS)
def test_a_retention_above_the_suggested_maximum_is_saved_with_a_warning(key):
    setting = Setting.objects.get(key=key)
    assert setting.ceiling is not None and setting.ceiling > 3651
    configuration.change(make_user("admin"), setting, "3651")
    setting.refresh_from_db()
    assert setting.value == "3651" and setting.warning_level == "range"
    assert AuditEvent.objects.get(action="setting.changed").detail["out_of_range"] is True


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("raw", ["0", "-5", "99999999999"])
def test_a_bad_stored_retention_never_makes_the_prune_drop_current_data(key, raw):
    run_partitions(day(-1))
    put(day(-1, 6, 0), [10], SUBJECT)
    put(day(0, 1, 0), [20], SUBJECT)
    put_average(day(-1, 6, 0), SUBJECT)
    Setting.objects.filter(key=key).update(value=raw)  # a direct edit, past the form
    forget()
    try:
        run_partitions(T)
    except CommandError:
        pass  # refusing to run is as safe as clamping; losing data is not
    assert has_partition(RAW, day(0)) and has_partition(RAW, day(-1))  # today and yesterday
    assert has_partition(AVERAGE, T.replace(day=1), months=True)  # this month's averages
    assert len(averages(f"subject_id = '{SUBJECT}'")) >= 1
    assert query(f"SELECT count(*) FROM {RAW} WHERE subject_id = %s", SUBJECT)[0][0] == 2
