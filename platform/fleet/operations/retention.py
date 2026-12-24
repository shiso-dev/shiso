"""Retention of finished operations (decisions 0059 and 0170, point 10).

`prune_operations` deletes an operation that is finished, older than the retention period and held
by nothing, with every row under it. It deletes rows the runtime role may not delete
(`agents_agenttaskresult` and `operations_planrevision` are append-only for `shiso_app`), so it
deletes as `shiso_prune` (decision 0182 point 3).

What holds an operation is `Operation.retention_holds`; what hangs off it is
`Operation.delete_children`. A module that adds rows to operations (discovery: scans) extends both,
so this module never names it. A re-scan is an operation too, with a period of its own: discovery
names them in `Operation.with_own_period`, which `prune_operations` leaves alone, and prunes them
through `among`.
"""

import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from base import retention
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from fleet.agents.models import AgentTaskResult
from fleet.operations.models import Approval, Operation, PlanRevision
from fleet.operations.services import TERMINAL
from mail.thread import purge

AUDIT_ACTION = "retention.operations_pruned"


def check_days(raw: str, record: object = None) -> None:
    """The setting's limit with its reason; what is no whole number is refused by its type."""
    if raw.strip().lstrip("+-").isdigit() and int(raw) < retention.KEEP_AT_LEAST_DAYS:
        raise ValueError(
            f"must be at least {retention.KEEP_AT_LEAST_DAYS}: a finished operation's plan, "
            "approvals and results are the record of who allowed what"
        )


def candidates(
    cutoff: datetime, among: models.QuerySet[Operation] | None = None
) -> models.QuerySet[Operation]:
    """Old, finished operations nothing holds: those of `among`, or all without a period of their
    own. One with a younger plan, approval or result (an agent may report late) waits for it, as
    the database would refuse to delete that row (operations.0010)."""
    if among is None:
        among = Operation.objects.exclude(pk__in=Operation.with_own_period().values("pk"))
    this = models.OuterRef("pk")
    return among.filter(
        ~models.Exists(PlanRevision.objects.filter(operation=this, created_at__gte=cutoff)),
        ~models.Exists(Approval.objects.filter(operation=this, approved_at__gte=cutoff)),
        ~models.Exists(
            AgentTaskResult.objects.filter(task__operation=this, received_at__gte=cutoff)
        ),
        state__in=TERMINAL,
        created_at__lt=cutoff,
        updated_at__lt=cutoff,
    ).exclude(pk__in=Operation.retention_holds().values("pk"))


def delete_audit_rows(ids: Sequence[uuid.UUID]) -> int:
    """The machine's audit events about these operations and what hangs off them
    (`audit_targets`). A person's stays its own period (decision 0181 point 16)."""
    count = 0
    machine = models.Q(actor=None) | models.Q(actor=system_actor())
    for operation in Operation.objects.filter(pk__in=ids):
        for target_type, target_ids in operation.audit_targets():
            events = AuditEvent.objects.filter(
                machine, target_type=target_type, target_id__in=target_ids
            ).exclude(action__startswith="retention.")
            count += retention.delete_protected(events)
    return count


def prune_operations(
    days: int,
    *,
    among: models.QuerySet[Operation] | None = None,
    action: str = AUDIT_ACTION,
    audit_rows: bool = False,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> Counter[str]:
    """Delete finished operations (`candidates`) older than `days`, `batch_size` operations per
    transaction (so a large first run neither holds long locks nor loses its progress if
    interrupted). With `dry_run`, only count the operations. With `audit_rows`, the audit events
    about them go too (a re-scan's: machine work nobody reads after the retention). Writes one
    audit event, named `action`, when anything was deleted."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = candidates(cutoff, among)
    if dry_run:
        return Counter(operations=old.count())
    total: Counter[str] = Counter()

    def delete(ids: list[uuid.UUID]) -> int:
        if audit_rows:  # first: `audit_targets` reads the rows the next lines delete
            total["audit_events"] += delete_audit_rows(ids)
        total.update(Operation.delete_children(ids))
        total["operations"] += retention.delete_protected(Operation.objects.filter(pk__in=ids))
        purge("operations.operation", ids)  # last: another connection, kept if a delete is refused
        return len(ids)

    retention.in_batches(old, batch_size, delete, using=retention.delete_db())
    if total["operations"]:
        detail = {"operations": total["operations"], "days": days, "cutoff": cutoff.isoformat()}
        retention.record(action, "operation", detail)
    return total
