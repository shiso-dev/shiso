"""`newest_rows` answers as the read of the whole day did, and reads about one row per subject."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import connection

from monitoring.health import LOOKBACK, newest_rows
from monitoring.models.metric import SubjectKind

from .monitoring_helpers import query, run_partitions

pytestmark = pytest.mark.django_db
NOW = datetime(2027, 3, 10, 2, 0, tzinfo=UTC)  # the lookback crosses midnight
DAY_READ = (
    "SELECT DISTINCT ON (subject_id) subject_id, received_at, agent_at, layout, v "
    "FROM monitoring_sample WHERE subject_kind = %s AND subject_id = ANY(%s) "
    "AND received_at >= %s ORDER BY subject_id, received_at DESC"
)


def add(subject: uuid.UUID, at: datetime, value: float, kind: int = 1, n: int = 1) -> None:
    """`n` samples of one subject, a minute apart, the newest at `at`."""
    query(
        "INSERT INTO monitoring_sample "
        "(subject_kind, subject_id, received_at, agent_at, layout, v) "
        "SELECT %s, %s, t, t, 1, ARRAY[%s + i, NULL]::real[] FROM generate_series(0, %s - 1) AS i, "
        "LATERAL (SELECT %s::timestamptz - i * interval '1 minute' AS t) AS s",
        kind, subject, value, n, at,
    )  # fmt: skip


def day_read(kind: int, ids: list[uuid.UUID]) -> dict[Any, tuple[Any, ...]]:
    found = query(DAY_READ, kind, ids, NOW - LOOKBACK)
    return {row[0]: tuple(row[1:]) for row in found}


def answer(kind: SubjectKind, ids: list[uuid.UUID]) -> dict[Any, tuple[Any, ...]]:
    rows = newest_rows(kind, ids, NOW)
    return {k: (r.received_at, r.agent_at, r.layout, r.v) for k, r in rows.items()}


def test_the_same_answer_as_reading_the_whole_day() -> None:
    run_partitions(NOW - timedelta(days=1))
    run_partitions(NOW)
    today, yesterday, edge, old, other, none, unpartitioned = (uuid.uuid4() for _ in range(7))
    add(today, NOW, 10, n=300)  # over two day partitions
    add(today, NOW, 900, kind=2)  # the same id as another kind
    add(yesterday, NOW - timedelta(hours=5), 20, n=3)
    add(edge, NOW - LOOKBACK, 30)
    add(old, NOW - LOOKBACK - timedelta(seconds=1), 40, n=5)
    add(other, NOW + timedelta(seconds=1), 50, n=2)  # a clock that is a moment ahead
    add(unpartitioned, NOW + timedelta(days=30), 60)  # held by the default partition
    ids = [today, yesterday, edge, old, other, none, unpartitioned]
    for kind in (SubjectKind.HOST, SubjectKind.ENVIRONMENT):
        for asked in (ids, ids[:1], [none], [old]):
            assert answer(kind, asked) == day_read(int(kind), asked), (kind, asked)
    assert set(answer(SubjectKind.HOST, ids)) == {today, yesterday, edge, other, unpartitioned}
    assert newest_rows(SubjectKind.HOST, [], NOW) == {}


def _leaves(node: dict[str, Any]) -> list[dict[str, Any]]:
    found = [node] if node.get("Relation Name", "").startswith("monitoring_sample") else []
    for child in node.get("Plans", []):
        found += _leaves(child)
    return found


def test_the_plan_reads_about_one_row_for_each_subject() -> None:
    run_partitions(NOW - timedelta(days=1))
    run_partitions(NOW)
    ids = [uuid.uuid4() for _ in range(50)]
    for subject in ids:
        add(subject, NOW, 1, n=500)
    query("ANALYZE monitoring_sample")
    sent: list[tuple[str, Any]] = []

    def keep(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        sent.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(keep):
        assert len(newest_rows(SubjectKind.HOST, ids, NOW)) == len(ids)
    ((sql, params),) = sent
    with connection.cursor() as cursor:
        cursor.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params)
        plan = cursor.fetchone()[0][0]["Plan"]
    leaves = _leaves(plan)
    read = sum(
        (
            n["Actual Rows"]
            + n.get("Rows Removed by Filter", 0)
            + n.get("Rows Removed by Index Recheck", 0)
        )
        * n["Actual Loops"]
        for n in leaves
    )
    used = [(n["Relation Name"], n["Node Type"], n.get("Index Name")) for n in leaves]
    print("rows read", read, sorted(set(used), key=str))
    # one for each subject in each day partition that holds its samples
    assert len(ids) <= read <= 3 * len(ids), (read, used)
    holding = [n for n in leaves if n["Actual Rows"]]
    assert all("pkey" in (n.get("Index Name") or "") for n in holding), used
