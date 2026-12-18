"""Retention of recorded server errors (decision 0132, on the model of 0059).

`audit_servererror` is insert-and-select only for the runtime role, so `prune_server_errors`
runs as the schema owner: `scripts/prune_server_errors.sh`.
"""

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent, ServerError

AUDIT_ACTION = "retention.server_errors_pruned"


def prune_server_errors(days: int, *, dry_run: bool = False, now: datetime | None = None) -> int:
    """Delete errors older than `days`; with `dry_run` only count them. Writes one audit event
    when anything was deleted."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = ServerError.objects.filter(occurred_at__lt=cutoff)
    if dry_run:
        return old.count()
    count = old.delete()[0]
    if count:
        audit.record(
            system_actor(),
            AUDIT_ACTION,
            ("server_error", "prune"),
            detail={"count": count, "days": days, "cutoff": cutoff.isoformat()},
        )
    return count


AUDIT_EVENTS_ACTION = "retention.audit_events_pruned"


def prune_audit_events(
    days: int, *, batch_size: int = 5000, dry_run: bool = False, now: datetime | None = None
) -> int:
    """Delete audit events older than `days`, `batch_size` rows per transaction (a large first run
    holds no long lock and keeps its progress if interrupted). Writes one audit event when
    anything was deleted, after the deletion, so the record of it is not itself deleted."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = AuditEvent.objects.filter(occurred_at__lt=cutoff)
    if dry_run:
        return old.count()
    total = 0
    while True:
        with transaction.atomic():
            ids = list(old.order_by("pk").values_list("pk", flat=True)[:batch_size])
            if not ids:
                break
            total += AuditEvent.objects.filter(pk__in=ids).delete()[0]
    if total:
        audit.record(
            system_actor(),
            AUDIT_EVENTS_ACTION,
            ("audit_event", "prune"),
            detail={"count": total, "days": days, "cutoff": cutoff.isoformat()},
        )
    return total
