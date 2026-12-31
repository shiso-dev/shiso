"""Resource leases with a fencing generation.

A lease gives one operation exclusive use of a resource (`"<type>:<id>"`, e.g. `environment:5`).
Every acquisition bumps the resource's generation, so an executor that still carries an older
generation can be told apart from the current holder (`check_fence`).

Deadlock freedom: `acquire` sorts the resources and takes every row lock (fence-row inserts, then
`SELECT ... FOR UPDATE`) in that one global order, so two operations can only queue behind each
other, never wait in a cycle. The order is the byte order of ASCII names (the format is validated
to ASCII), which Python's `sorted` and PostgreSQL's "C" collation agree on.

Expiry never says the old holder stopped: it releases the lease and flags the resource
`needs_reconciliation`, which blocks new leases until an administrator reconciles it or the old
holder's end is heard after all (`settle`). A turn (`TURN`) only keeps an order, so it is never
flagged: one job that nobody heard of again would stop those of every environment on its server.
"""

import re
from collections.abc import Iterable
from datetime import datetime, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models.functions import Collate
from django.utils import timezone

from base.accounts import action_reasons
from base.accounts.models import User
from base.accounts.services import is_administrator, system_actor
from base.audit import services as audit
from fleet.operations.models import Operation, OperationTarget, ResourceFence, ResourceLease

_RESOURCE_RE = re.compile(r"[a-z][a-z0-9_]{0,31}:[A-Za-z0-9][A-Za-z0-9_.-]{0,126}", re.ASCII)
MAX_NOTE_LENGTH = 500
TURN = "jobs:"  # and the host's id: whose job may run on that server now


class LeaseConflict(Exception):
    """Some resource is leased by another operation or awaits reconciliation; nothing was taken."""

    def __init__(self, resources: list[str]) -> None:
        super().__init__(f"Resources unavailable: {', '.join(resources)}")
        self.resources = resources


def resource_id(source: models.Model) -> str:
    """Canonical resource string for a Client/Project/Environment or an `OperationTarget`."""
    if isinstance(source, OperationTarget):
        target: models.Model | None = (
            source.target_client
            or source.target_project
            or source.target_environment
            or source.target_host
        )
        assert target is not None  # the table constraint: exactly one target is set
        source = target
    return f"{source._meta.model_name}:{source.pk}"


def canonical_resources(resources: Iterable[str]) -> list[str]:
    result = sorted(set(resources))
    if not result:
        raise ValidationError("At least one resource is required.")
    for resource in result:
        if not _RESOURCE_RE.fullmatch(resource):
            raise ValidationError(f"Invalid resource identity: {resource!r}.")
    return result


@transaction.atomic
def acquire(
    operation: Operation,
    resources: Iterable[str],
    ttl: timedelta,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Lease every resource for `operation`, or none. Returns `{resource: generation}`.

    Re-acquiring what the operation already holds returns the existing generations, and the lease
    then lasts for at least `ttl` from now; it is never shortened. Raises `LeaseConflict` if any
    resource is held by another operation or needs reconciliation.
    """
    if ttl <= timedelta(0):
        raise ValidationError("The lease duration must be positive.")
    now = now or timezone.now()
    names = canonical_resources(resources)

    ResourceFence.objects.bulk_create(
        [ResourceFence(resource=r) for r in names], ignore_conflicts=True
    )  # ON CONFLICT DO NOTHING; rows are inserted in sorted order
    fences = list(
        ResourceFence.objects.select_for_update()
        .filter(resource__in=names)
        .order_by(Collate("resource", "C"))
    )
    held = {
        lease.resource: lease
        for lease in ResourceLease.objects.filter(resource__in=names, released_at__isnull=True)
    }
    blocked = [
        f.resource
        for f in fences
        if (f.resource in held and held[f.resource].operation_id != operation.pk)
        or (f.resource not in held and f.needs_reconciliation)
    ]
    if blocked:
        raise LeaseConflict(blocked)

    result: dict[str, int] = {}
    for fence in fences:
        if fence.resource in held:
            lease = held[fence.resource]
            result[fence.resource] = lease.generation
            if lease.expires_at < now + ttl:  # nobody else can have had it: it was never released
                lease.expires_at = now + ttl
                lease.save(update_fields=["expires_at"])
            continue
        fence.generation += 1
        fence.save(update_fields=["generation", "updated_at"])
        ResourceLease.objects.create(
            resource=fence.resource,
            operation=operation,
            generation=fence.generation,
            acquired_at=now,
            expires_at=now + ttl,
        )
        result[fence.resource] = fence.generation
    return result


def release(
    operation: Operation,
    resources: Iterable[str] | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """Release the operation's unreleased leases (all, or only `resources`). Returns the count.

    A lease that already expired is already released, so this does not clear its
    reconciliation flag (`settle` does).
    """
    leases = ResourceLease.objects.filter(operation=operation, released_at__isnull=True)
    if resources is not None:
        leases = leases.filter(resource__in=canonical_resources(resources))
    return leases.update(released_at=now or timezone.now())


@transaction.atomic
def settle(operation: Operation) -> None:
    """The end of everything the operation did is known: give back all it holds, and also what waits
    for a person only because its own lease ran out before that end was heard."""
    release(operation)
    own = ResourceLease.objects.filter(operation=operation).order_by("generation")
    held = dict(own.values_list("resource", "generation"))  # the last one of each
    fences = ResourceFence.objects.select_for_update().filter(
        needs_reconciliation=True, resource__in=held
    )
    for fence in fences.order_by(Collate("resource", "C")):
        if fence.generation == held[fence.resource]:  # else somebody had it after this operation
            _unblock(fence, system_actor(), "The operation has ended with a known result.")


def expire_leases(now: datetime | None = None) -> int:
    """Release unreleased leases past `expires_at` and flag their resources. Returns the count."""
    now = now or timezone.now()
    return _expire(ResourceLease.objects.filter(expires_at__lte=now), now)


def give_up(operation: Operation, resources: Iterable[str]) -> int:
    """End these leases of the operation as if their time were over: nobody will hear any more what
    became of its work there, so a person may look and reconcile now."""
    leases = ResourceLease.objects.filter(operation=operation, resource__in=resources)
    return _expire(leases, timezone.now())


def _expire(leases: models.QuerySet[ResourceLease], now: datetime) -> int:
    candidates = leases.filter(released_at__isnull=True)
    expired = 0
    for resource in sorted(candidates.values_list("resource", flat=True)):
        with transaction.atomic():  # one short transaction per resource; fence first, as acquire
            fence = ResourceFence.objects.select_for_update().get(resource=resource)
            lease = candidates.select_for_update().filter(resource=resource).first()
            if lease is None:  # released in the meantime
                continue
            lease.released_at = now
            lease.save(update_fields=["released_at"])
            if not resource.startswith(TURN):
                fence.needs_reconciliation = True
                fence.reconciliation_reason = f"lease expired for operation {lease.operation_id}"
                fence.save(
                    update_fields=["needs_reconciliation", "reconciliation_reason", "updated_at"]
                )
            audit.record(
                system_actor(),
                "lease.expired",
                lease,
                detail={
                    "resource": resource,
                    "operation_id": str(lease.operation_id),
                    "generation": lease.generation,
                },
            )
            expired += 1
    return expired


@audit.audit_denial("lease.reconciled", "operations.resourcefence")
@transaction.atomic
def reconcile(actor: User, resource: str, note: str) -> ResourceFence:
    """An administrator confirms the old holder's effect is dealt with; unblocks the resource."""
    if not is_administrator(actor):
        raise PermissionDenied(action_reasons.ADMINISTRATOR_ROLE_REQUIRED)
    note = note.strip()
    if not 1 <= len(note) <= MAX_NOTE_LENGTH:
        raise ValidationError({"note": [f"1 to {MAX_NOTE_LENGTH} characters."]})
    (resource,) = canonical_resources([resource])
    fence = ResourceFence.objects.select_for_update().filter(resource=resource).first()
    if fence is None or not fence.needs_reconciliation:
        raise ValidationError("The resource is not awaiting reconciliation.")
    _unblock(fence, actor, note)
    return fence


def _unblock(fence: ResourceFence, actor: User, note: str) -> None:
    fence.needs_reconciliation = False
    fence.reconciliation_reason = ""
    fence.save(update_fields=["needs_reconciliation", "reconciliation_reason", "updated_at"])
    audit.record(
        actor,
        "lease.reconciled",
        fence,
        detail={"resource": fence.resource, "generation": fence.generation, "note": note},
    )


def check_fence(resource: str, generation: int) -> bool:
    """True only if `generation` is the resource's current one and an unexpired, unreleased lease
    holds it. Fails closed past `expires_at` even before `expire_leases` has swept the lease."""
    return (
        ResourceFence.objects.filter(resource=resource, generation=generation).exists()
        and ResourceLease.objects.filter(
            resource=resource,
            generation=generation,
            released_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).exists()
    )
