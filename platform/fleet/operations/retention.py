"""Retention of finished operations (decisions 0059 and 0170, point 10).

`prune_operations` deletes an operation that is finished, older than the retention period and held
by nothing, with every row under it. It deletes rows the runtime role may not delete
(`agents_agenttaskresult` and `operations_planrevision` are append-only for `shiso_app`), so it
runs as the schema owner: `scripts/prune_operations.sh`, or the scheduled job.

What holds an operation is `Operation.retention_holds`; what hangs off it is
`Operation.delete_children`. A module that adds rows to operations (discovery: scans) extends both,
so this module never names it. A re-scan is an operation too: discovery prunes the ones whose key
starts `rescan:` sooner, through `key_prefix`.
"""

from collections import Counter
from datetime import datetime, timedelta

from django.db import models, transaction
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from fleet.operations.models import Operation
from fleet.operations.services import TERMINAL

AUDIT_ACTION = "retention.operations_pruned"


def candidates(cutoff: datetime, key_prefix: str = "") -> models.QuerySet[Operation]:
    """Old, finished operations nothing holds, whose idempotency key starts with `key_prefix`."""
    old = Operation.objects.filter(
        idempotency_key__startswith=key_prefix, state__in=TERMINAL, updated_at__lt=cutoff
    ).exclude(pk__in=Operation.retention_holds().values("pk"))
    # a re-scan has no approval; if one appears, keep the record
    return old.exclude(approvals__isnull=False) if key_prefix else old


def prune_operations(
    days: int,
    *,
    key_prefix: str = "",
    action: str = AUDIT_ACTION,
    batch_size: int = 500,
    dry_run: bool = False,
    now: datetime | None = None,
) -> Counter[str]:
    """Delete finished operations older than `days`, `batch_size` operations per transaction (so a
    large first run neither holds long locks nor loses its progress if interrupted). With
    `dry_run`, only count the operations. Writes one audit event, named `action`, when anything
    was deleted."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    if dry_run:
        return Counter(operations=candidates(cutoff, key_prefix).count())
    total: Counter[str] = Counter()
    while True:
        with transaction.atomic():
            ordered = candidates(cutoff, key_prefix).order_by("updated_at", "pk")
            ids = list(ordered.values_list("pk", flat=True)[:batch_size])
            if not ids:
                break
            total.update(Operation.delete_children(ids))
            total["operations"] += Operation.objects.filter(pk__in=ids).delete()[0]
    if total["operations"]:
        audit.record(
            system_actor(),
            action,
            ("operation", "prune"),
            detail={"operations": total["operations"], "days": days, "cutoff": cutoff.isoformat()},
        )
    return total
