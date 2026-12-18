"""Retention of what an agent sent (decision 0170, point 10.6): the `output` of a task result is
cleared after 90 days. The result row stays (state, fence and journal order are the evidence of
what ran); only the payload goes. `agents_agenttaskresult` is append-only for the runtime role, so
`prune_task_outputs` runs as the schema owner, from the scheduled job."""

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from fleet.agents.models import AgentTaskResult

AUDIT_ACTION = "retention.task_outputs_pruned"


def prune_task_outputs(
    days: int, *, batch_size: int = 1000, dry_run: bool = False, now: datetime | None = None
) -> int:
    """Clear outputs older than `days`, `batch_size` rows per transaction; with `dry_run` only
    count them. Writes one audit event when anything was cleared."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = AgentTaskResult.objects.filter(received_at__lt=cutoff, output__isnull=False)
    if dry_run:
        return old.count()
    total = 0
    while True:
        with transaction.atomic():
            ids = list(old.order_by("pk").values_list("pk", flat=True)[:batch_size])
            if not ids:
                break
            total += AgentTaskResult.objects.filter(pk__in=ids).update(output=None)
    if total:
        audit.record(
            system_actor(),
            AUDIT_ACTION,
            ("agent_task_result", "prune"),
            detail={"count": total, "days": days, "cutoff": cutoff.isoformat()},
        )
    return total
