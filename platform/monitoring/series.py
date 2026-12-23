"""One metric over time for one subject, for the charts of the Health tabs.

A day comes from its single measurements while they are kept, else from its five-minute averages
(`partitions.py` averages and drops whole UTC days). Each day is asked by itself: one that could
not be averaged is kept while later ones are dropped. The server buckets the answer to at most
`MAX_POINTS`, and an empty bucket is a point with no value: a gap, never a zero.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.db import connection

from monitoring import catalogue
from monitoring.models.metric import SubjectKind

MAX_POINTS = 300
ORIGIN = "2000-01-01 00:00+00"
RANGES = {
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "90d": timedelta(days=90),
}
QUERY = f"""
WITH single AS MATERIALIZED (
    SELECT received_at, v[%(at)s]::float8 AS value
    FROM monitoring_sample
    WHERE subject_kind = %(kind)s AND subject_id = ANY(%(ids)s) AND layout = %(layout)s
      AND received_at >= %(start)s AND received_at < %(end)s
), days AS MATERIALIZED (  -- a short list: comparing with every measurement is slow
    SELECT DISTINCT (received_at AT TIME ZONE 'UTC')::date AS day FROM single
), picked AS (
    SELECT date_bin(%(bucket)s, received_at, TIMESTAMPTZ '{ORIGIN}') AS t,
           sum(value) AS total, count(value) AS n
    FROM single
    GROUP BY 1
    UNION ALL
    SELECT date_bin(%(bucket)s, bucket_at, TIMESTAMPTZ '{ORIGIN}'),
           sum(avg[%(at)s]::float8 * n[%(at)s]), sum(n[%(at)s])
    FROM monitoring_sample_average
    WHERE subject_kind = %(kind)s AND subject_id = ANY(%(ids)s) AND layout = %(layout)s
      AND bucket_at >= %(start)s AND bucket_at < %(end)s
      AND (bucket_at AT TIME ZONE 'UTC')::date NOT IN (SELECT day FROM days)
    GROUP BY 1
)
SELECT g.t, sum(p.total) / NULLIF(sum(p.n), 0)
FROM generate_series(
    date_bin(%(bucket)s, %(start)s, TIMESTAMPTZ '{ORIGIN}'), %(end)s, %(bucket)s
) g(t)
LEFT JOIN picked p ON p.t = g.t
GROUP BY g.t ORDER BY g.t
"""


@dataclass(frozen=True)
class Target:
    kind: SubjectKind
    ids: list[Any]  # the subject ids (a server has one per agent it ever had)
    position: int  # in the array, 0-based


def bucket_for(span: timedelta) -> timedelta:
    """The bucket that keeps the answer within `MAX_POINTS`, in whole minutes."""
    minutes = math.ceil(span.total_seconds() / (MAX_POINTS - 2) / 60)
    return timedelta(minutes=max(1, minutes))


def points(target: Target, span: timedelta, now: datetime) -> list[dict[str, Any]]:
    start = now - span
    parameters: dict[str, Any] = {
        "bucket": bucket_for(span),
        "at": target.position + 1,  # PostgreSQL arrays count from 1
        "kind": int(target.kind),
        "ids": target.ids,
        "layout": catalogue.LAYOUT,  # shortcut: layout 1 only, until a layout 2 exists
        "start": start,
        "end": now,
    }
    with connection.cursor() as cursor:
        cursor.execute(QUERY, parameters)
        return [
            {"at": moment.isoformat(), "value": None if value is None else float(value)}
            for moment, value in cursor.fetchall()
        ]
