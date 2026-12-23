"""Retention of scheduled re-scan history (decision 0059).

Every 15 minutes each host with adopted resources gets a `host.discover` operation (`rescan.py`),
and nothing else ever deletes it sooner than the operations' own retention. `prune_rescans`
removes the old ones. The pruning itself is fleet's (`fleet.operations.retention`); this module
names the re-scan key, and the scans an operation carries (`extensions.py`).

Only an operation that is a scheduled re-scan (`rescans`), in a terminal state and older than the
cutoff goes. Never one whose scan is still referenced by inventory (a resource's
first or last scan, a relation's last scan, an open drift proposal): that is the evidence for what
the platform shows today. A settled proposal lets go of its scan (it keeps its summary, and goes
itself after `fleet.operation_retention_days`: `prune_drift_proposals`). Manual scans have other
keys. The audit rows of a pruned re-scan go with it (machine work: about 190 a host a day); the key
`rescan:<host>:<slot>` names a past 15-minute slot, so no later request repeats it and deleting
the operation frees nothing that matters.
"""

from collections import Counter
from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from base import retention
from base.accounts.services import system_actor
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.operations import retention as fleet_retention
from fleet.operations.models import Operation

PREFIX = "rescan:"
AUDIT_ACTION = "retention.rescans_pruned"
PROPOSALS_ACTION = "retention.drift_proposals_pruned"


def rescans() -> models.QuerySet[Operation]:
    """The scheduled re-scans: the system actor's operations with their key. The keep rule in the
    database says the same (discovery.0008)."""
    return Operation.objects.filter(principal=system_actor(), idempotency_key__startswith=PREFIX)


def referenced_scans() -> models.QuerySet[Scan]:
    """The scans the inventory still points at: what the platform shows today rests on them."""
    return Scan.objects.filter(
        models.Q(pk__in=Resource.objects.values("first_scan_id"))
        | models.Q(pk__in=Resource.objects.values("last_scan_id"))
        | models.Q(pk__in=Relation.objects.values("last_scan_id"))
        | models.Q(
            pk__in=DriftProposal.objects.filter(state=DriftProposal.State.OPEN).values("scan_id")
        )
    )


def prune_rescans(
    days: int,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> Counter[str]:
    return fleet_retention.prune_operations(
        days,
        among=rescans().filter(approvals__isnull=True),  # none has one; if it does, keep the record
        action=AUDIT_ACTION,
        audit_rows=True,
        batch_size=batch_size,
        dry_run=dry_run,
        now=now,
    )


def prune_drift_proposals(
    days: int,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> int:
    """Delete proposals settled more than `days` ago; an open one never goes."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = DriftProposal.objects.exclude(state=DriftProposal.State.OPEN).filter(
        resolved_at__lt=cutoff
    )
    if dry_run:
        return old.count()
    count = retention.delete_in_batches(old, batch_size)
    if count:
        detail = {"count": count, "days": days, "cutoff": cutoff.isoformat()}
        retention.record(PROPOSALS_ACTION, "drift_proposal", detail)
    return count
