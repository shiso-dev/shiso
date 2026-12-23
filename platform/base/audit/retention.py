"""Retention of recorded server errors and of audit events (decisions 0132, 0170, 0176, 0178).

`audit_servererror` and `audit_auditevent` are insert-and-select only for the runtime role, so
their prunes delete as `shiso_prune` (decision 0182 point 3).
"""

from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from base import retention
from base.accounts.services import system_actor
from base.audit.models import AuditEvent, ServerError
from base.configuration.values import settings_value

AUDIT_ACTION = "retention.server_errors_pruned"
AUDIT_EVENTS_ACTION = "retention.audit_events_pruned"


def prune_server_errors(
    days: int, *, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False,
    now: datetime | None = None,
) -> int:  # fmt: skip
    """Delete errors older than `days`; with `dry_run` only count them. Writes one audit event
    when anything was deleted."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = ServerError.objects.filter(occurred_at__lt=cutoff)
    if dry_run:
        return old.count()
    count = retention.delete_in_batches(old, batch_size, protected=True)
    if count:
        detail = {"count": count, "days": days, "cutoff": cutoff.isoformat()}
        retention.record(AUDIT_ACTION, "server_error", detail)
    return count


def prune_audit_events(
    days: int,
    system_days: int | None = None,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> int:
    """Delete audit events older than `days`, and the routine ones of the system actor older than
    `system_days` (its failures and its own `retention.*` records keep the long period: people must
    see those). Writes one audit event when anything was deleted, after the deletion, so the record
    of it is not itself deleted."""
    if system_days is None:
        system_days = int(settings_value("base.system_audit_retention_days"))
    now = now or timezone.now()
    cutoff = now - timedelta(days=days)
    # The short machine period covers only routine system rows. The system actor's failures and its
    # own `retention.*` rows are excluded, so they keep the long period: the record of what was
    # deleted must outlive the deletion (decision 0178).
    routine = (
        models.Q(actor=system_actor(), occurred_at__lt=now - timedelta(days=system_days))
        & ~models.Q(outcome=AuditEvent.Outcome.FAILED)
        & ~models.Q(action__startswith="retention.")
    )
    old = AuditEvent.objects.filter(models.Q(occurred_at__lt=cutoff) | routine)
    if dry_run:
        return old.count()
    total = retention.delete_in_batches(old, batch_size, protected=True)
    if total:
        detail = {"count": total, "days": days, "system_days": system_days}
        retention.record(
            AUDIT_EVENTS_ACTION, "audit_event", detail | {"cutoff": cutoff.isoformat()}
        )
    return total
