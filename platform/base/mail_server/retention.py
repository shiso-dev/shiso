"""An email row that stopped (sent, skipped or given up) is kept
`base.mail_queue_retention_days`, then pruned. A waiting one is never pruned."""

from datetime import datetime, timedelta

from django.utils import timezone

from base import retention
from base.mail_server.models import OutgoingMail

AUDIT_ACTION = "retention.mail_queue_pruned"


def prune_queue(
    days: int,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = OutgoingMail.objects.filter(stopped_at__lt=cutoff)
    if dry_run:
        return old.count()
    count = retention.delete_in_batches(old, batch_size)
    if count:
        detail = {"count": count, "days": days, "cutoff": cutoff.isoformat()}
        retention.record(AUDIT_ACTION, "outgoing_mail", detail)
    return count
