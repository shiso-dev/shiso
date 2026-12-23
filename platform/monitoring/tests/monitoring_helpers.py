# ruff: noqa: E501
"""M06-2 helpers. Everything the tests assume about names the brief does not spell out is here, in
one place: the model names `monitoring.ProbeSlot` and `monitoring.Metric` and their fields, the
series `subject` text and the shape of its answer."""

import json
import re
from datetime import UTC as UTC
from datetime import datetime, timedelta
from io import StringIO
from typing import Any

from django.apps import apps
from django.core.management import call_command
from django.db import connection

from base.tests.agents_helpers import PROTOCOL

NIL = "00000000-0000-0000-0000-000000000000"
RAW, AVERAGE = "monitoring_sample", "monitoring_sample_average"

_PATTERN = json.loads((PROTOCOL / "schemas" / "sample.json").read_text())["properties"]["values"][
    "propertyNames"
]["pattern"]
HOST_NAMES = re.search(r"host\\\.\(([^)]*)\)", _PATTERN).group(1).split("|")  # type: ignore[union-attr]
PROBE_NAMES = re.search(r"\\\.\(([a-z_|]*)\)\)\$$", _PATTERN).group(1).split("|")  # type: ignore[union-attr]
SLOTS = 3


def host_position(name: str) -> int:
    return HOST_NAMES.index(name)


def probe_position(slot: int, name: str) -> int:
    return slot * len(PROBE_NAMES) + PROBE_NAMES.index(name)


def ms(when: datetime) -> int:
    return int(when.timestamp() * 1000)


def at(v: list[float | None], position: int) -> float | None:
    """A position beyond the array's length reads as NULL (decision: old rows need no rewrite)."""
    return v[position] if position < len(v) else None


def query(sql: str, *params: Any) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def rows(table: str = RAW, where: str = "true", *params: Any) -> list[dict[str, Any]]:
    order = "received_at" if table == RAW else "bucket_at"
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT *, tableoid::regclass::text AS part FROM {table} WHERE {where} ORDER BY {order}",
            params,
        )
        names = [c.name for c in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def bound(partition: str) -> str:
    """The partition bound as PostgreSQL prints it (the session runs in UTC)."""
    return str(
        query(
            "SELECT pg_get_expr(relpartbound, oid) FROM pg_class WHERE oid = %s::regclass",
            partition,
        )[0][0]
    )


def partitions(table: str) -> list[str]:
    return [
        b
        for (b,) in query(
            "SELECT pg_get_expr(c.relpartbound, c.oid) FROM pg_inherits i "
            "JOIN pg_class c ON c.oid = i.inhrelid WHERE i.inhparent = %s::regclass",
            table,
        )
    ]


def has_partition(table: str, day: datetime, *, months: bool = False) -> bool:
    start = day.strftime("%Y-%m-01" if months else "%Y-%m-%d")
    return any(f"FROM ('{start} 00:00:00+00')" in b for b in partitions(table))


def run_partitions(now: datetime) -> str:
    out = StringIO()
    call_command("monitoring_partitions", "--now", now.isoformat(), stdout=out)
    return out.getvalue()


def put(received_at: datetime, v: list[float | None], subject: str = NIL, kind: int = 1) -> None:
    query(
        f"INSERT INTO {RAW} (subject_kind, subject_id, received_at, agent_at, layout, v) "
        "VALUES (%s, %s, %s, %s, 1, %s)",
        kind, subject, received_at, received_at, v,
    )  # fmt: skip


def put_average(bucket_at: datetime, subject: str = NIL, kind: int = 1) -> None:
    query(
        f"INSERT INTO {AVERAGE} (subject_kind, subject_id, bucket_at, layout, avg, min, max, n) "
        "VALUES (%s, %s, %s, 1, %s, %s, %s, %s)",
        kind, subject, bucket_at, [1.0], [1.0], [1.0], [1],
    )  # fmt: skip


def probe_slot(environment: Any, probe_id: str = "web1", slot: int = 0) -> Any:
    return apps.get_model("monitoring", "ProbeSlot").objects.create(
        environment=environment, probe_id=probe_id, slot=slot
    )


def agent_sample(when: datetime, **values: int) -> dict[str, Any]:
    return {"at_ms": ms(when), "values": values}


def series_points(response: Any) -> list[dict[str, Any]]:
    """The answer is `{"points": [{"at": ..., "value": number or null}, ...]}`."""
    points: list[dict[str, Any]] = response.json()["points"]
    return points


def series_url(environment: Any, metric: str, span: str) -> str:
    return f"/api/v1/monitoring/series/?subject=environment:{environment.pk}&metric={metric}&range={span}"


DAY = timedelta(days=1)
