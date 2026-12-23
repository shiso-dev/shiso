"""The delivery log is kept `monitoring.delivery_retention_days` (decision 0170, point 10.4), then
pruned, whatever the state."""

from datetime import datetime, timedelta

from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from monitoring.models import Delivery

AUDIT_ACTION = "retention.deliveries_pruned"


def prune_deliveries(days: int, *, dry_run: bool = False, now: datetime | None = None) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = Delivery.objects.filter(created_at__lt=cutoff)
    if dry_run:
        return old.count()
    count = old.delete()[0]
    if count:
        audit.record(
            system_actor(),
            AUDIT_ACTION,
            ("delivery", "prune"),
            detail={"count": count, "days": days, "cutoff": cutoff.isoformat()},
        )
    return count
