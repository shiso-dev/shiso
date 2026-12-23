"""The database-size watch (decision 0170, point 10.5): once an hour, as the system actor, store
`platform.database_bytes` as the newest `platform` row, and name the largest tables. The alert
that reads the limit is declared in M06-3; this only records. A row in a default partition (no
partition for its day) is reported too, and an over-limit size or such a row is an audit event."""

from datetime import datetime
from typing import Any

from django.db import connection

from base.accounts.services import system_actor
from base.audit import services as audit
from base.configuration.values import settings_value
from monitoring import catalogue, partitions
from monitoring.ingest import minute_of
from monitoring.models.metric import SubjectKind

NIL = "00000000-0000-0000-0000-000000000000"
AUDIT_ACTION = "monitoring.database_size_watch"
LARGEST = 5


def largest_tables() -> list[tuple[str, int]]:
    """The tables that take the most room; a partitioned table counts all its partitions."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT coalesce(pg_partition_root(c.oid), c.oid)::regclass::text AS name, "
            "sum(pg_total_relation_size(c.oid))::bigint AS bytes "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') GROUP BY 1 "
            "ORDER BY 2 DESC LIMIT %s",
            [LARGEST],
        )
        return [(name, int(size)) for name, size in cursor.fetchall()]


def record(now: datetime) -> dict[str, Any]:
    """Store the size and return what the job reports."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_database_size(current_database())")
        size = int(cursor.fetchone()[0])
        position = catalogue.positions(SubjectKind.PLATFORM)["platform.database_bytes"]
        minute = minute_of(now)
        cursor.execute(
            "INSERT INTO monitoring_sample (subject_kind, subject_id, received_at, agent_at, "
            "layout, v) VALUES (%s, %s, %s, %s, %s, %s::real[]) ON CONFLICT DO NOTHING",
            [
                int(SubjectKind.PLATFORM),
                NIL,
                minute,
                minute,
                catalogue.LAYOUT,
                [None] * position + [size],
            ],
        )
    limit = int(settings_value("monitoring.database_size_limit_mb")) * 1024 * 1024
    default_rows = partitions.default_rows()
    report = {
        "bytes": size,
        "limit": limit,
        "default_rows": sum(default_rows.values()),
        "largest": [f"{name} {bytes_}" for name, bytes_ in largest_tables()],
    }
    if size > limit or report["default_rows"]:
        audit.record(system_actor(), AUDIT_ACTION, ("platform", "database"), detail=report)
    return report
