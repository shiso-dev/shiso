"""The nonce store (agent-v1.md section 4.4, step 9): a table whose primary key refuses a repeat."""

from datetime import datetime, timedelta

from django.db import connection
from django.utils import timezone

from base import retention
from fleet.agents import protocol
from fleet.agents.models import AgentNonce


def record_nonce(key: str) -> bool:
    """Spend `key`; False if it was already spent. One statement, so two requests at once cannot
    both win (the database decides at the unique key)."""
    table = connection.ops.quote_name(AgentNonce._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} (key, created_at) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            [key, timezone.now()],
        )
        return bool(cursor.rowcount == 1)


def prune_nonces(
    *, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False, now: datetime | None = None
) -> int:
    """Delete nonces older than the retention time; with `dry_run` only count them."""
    cutoff = (now or timezone.now()) - timedelta(seconds=protocol.NONCE_RETENTION_SECONDS)
    old = AgentNonce.objects.filter(created_at__lt=cutoff)
    return old.count() if dry_run else retention.delete_in_batches(old, batch_size)
