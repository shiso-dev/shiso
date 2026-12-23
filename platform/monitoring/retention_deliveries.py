"""The delivery log is kept `monitoring.delivery_retention_days` (decision 0170, point 10.4), then
pruned, whatever the state."""

from datetime import datetime, timedelta

from django.utils import timezone

from base import retention
from monitoring.models import Delivery

AUDIT_ACTION = "retention.deliveries_pruned"


def prune_deliveries(
    days: int,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = Delivery.objects.filter(created_at__lt=cutoff)
    if dry_run:
        return old.count()
    count = retention.delete_in_batches(old, batch_size, protected=True)
    if count:
        detail = {"count": count, "days": days, "cutoff": cutoff.isoformat()}
        retention.record(AUDIT_ACTION, "delivery", detail)
    return count
