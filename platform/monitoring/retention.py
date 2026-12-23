"""Incident history is kept `monitoring.incident_retention_days` (decision 0170, point 10.4), then
pruned, whatever the state. Rules, windows and mutes are configuration and stay."""

from datetime import datetime, timedelta

from django.utils import timezone

from base import retention
from base.accounts.services import system_actor
from base.audit import services as audit
from monitoring.models import Incident

AUDIT_ACTION = "retention.incidents_pruned"


def prune_incidents(
    days: int,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = Incident.objects.filter(last_seen_at__lt=cutoff)
    if dry_run:
        return old.count()
    count = retention.delete_in_batches(old, batch_size)
    if count:
        audit.record(
            system_actor(),
            AUDIT_ACTION,
            ("incident", "prune"),
            detail={"count": count, "days": days, "cutoff": cutoff.isoformat()},
        )
    return count
