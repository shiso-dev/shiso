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

import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from base import retention
from base.audit.models import AuditEvent
from fleet.operations.models import Operation
from fleet.operations.services import TERMINAL
from mail.thread import purge

AUDIT_ACTION = "retention.operations_pruned"


def candidates(cutoff: datetime, key_prefix: str = "") -> models.QuerySet[Operation]:
    """Old, finished operations nothing holds, whose idempotency key starts with `key_prefix`."""
    old = Operation.objects.filter(
        idempotency_key__startswith=key_prefix, state__in=TERMINAL, updated_at__lt=cutoff
    ).exclude(pk__in=Operation.retention_holds().values("pk"))
    # a re-scan has no approval; if one appears, keep the record
    return old.exclude(approvals__isnull=False) if key_prefix else old


def delete_audit_rows(ids: Sequence[uuid.UUID]) -> int:
    """The audit events about these operations and what hangs off them (`audit_targets`)."""
    count = 0
    for operation in Operation.objects.filter(pk__in=ids):
        for target_type, target_ids in operation.audit_targets():
            events = AuditEvent.objects.filter(target_type=target_type, target_id__in=target_ids)
            count += events.delete()[0]
    return count


def prune_operations(
    days: int,
    *,
    key_prefix: str = "",
    action: str = AUDIT_ACTION,
    audit_rows: bool = False,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> Counter[str]:
    """Delete finished operations older than `days`, `batch_size` operations per transaction (so a
    large first run neither holds long locks nor loses its progress if interrupted). With
    `dry_run`, only count the operations. With `audit_rows`, the audit events about them go too
    (a re-scan's: machine work nobody reads after the retention). Writes one audit event, named
    `action`, when anything was deleted."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = candidates(cutoff, key_prefix)
    if dry_run:
        return Counter(operations=old.count())
    total: Counter[str] = Counter()

    def delete(ids: list[uuid.UUID]) -> int:
        if audit_rows:  # first: `audit_targets` reads the rows the next lines delete
            total["audit_events"] += delete_audit_rows(ids)
        purge("operations.operation", ids)
        total.update(Operation.delete_children(ids))
        total["operations"] += Operation.objects.filter(pk__in=ids).delete()[0]
        return len(ids)

    retention.in_batches(old, batch_size, delete)
    if total["operations"]:
        detail = {"operations": total["operations"], "days": days, "cutoff": cutoff.isoformat()}
        retention.record(action, "operation", detail)
    return total
