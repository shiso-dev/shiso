"""Retention of scheduled re-scan history (decision 0059).

Every 15 minutes each host with adopted resources gets a `host.discover` operation (`rescan.py`),
and nothing else ever deletes it sooner than the operations' own retention. `prune_rescans`
removes the old ones. The pruning itself is fleet's (`fleet.operations.retention`); this module
names the re-scan key, and the scans an operation carries (`extensions.py`).

Only an operation that is a scheduled re-scan (idempotency key `rescan:`), in a terminal state and
older than the cutoff goes. Never one whose scan is still referenced by inventory (a resource's
first or last scan, a relation's last scan, a drift proposal): that is the evidence for what the
platform shows today. Manual scans have other keys. Audit rows are not touched (their retention is
separate); the key `rescan:<host>:<slot>` names a past 15-minute slot, so no later request repeats
it and deleting the operation frees nothing that matters.
"""

from collections import Counter
from datetime import datetime

from django.db import models

from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.operations import retention

PREFIX = "rescan:"
AUDIT_ACTION = "retention.rescans_pruned"


def referenced_scans() -> models.QuerySet[Scan]:
    """The scans the inventory still points at: what the platform shows today rests on them."""
    return Scan.objects.filter(
        models.Q(pk__in=Resource.objects.values("first_scan_id"))
        | models.Q(pk__in=Resource.objects.values("last_scan_id"))
        | models.Q(pk__in=Relation.objects.values("last_scan_id"))
        | models.Q(pk__in=DriftProposal.objects.values("scan_id"))
    )


def prune_rescans(
    days: int, *, batch_size: int = 500, dry_run: bool = False, now: datetime | None = None
) -> Counter[str]:
    return retention.prune_operations(
        days,
        key_prefix=PREFIX,
        action=AUDIT_ACTION,
        batch_size=batch_size,
        dry_run=dry_run,
        now=now,
    )
