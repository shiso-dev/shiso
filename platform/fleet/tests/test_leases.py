"""P16: resource leases and fencing generations (real PostgreSQL, concurrent sessions)."""

import uuid
from datetime import timedelta
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tests.leases_helpers import race
from fleet.operations import leases
from fleet.operations.models import Operation, OperationTarget, ResourceFence, ResourceLease

TTL = timedelta(minutes=5)
R1, R2, R3 = "environment:1", "environment:2", "environment:3"


def make_op(principal=None) -> Operation:
    return Operation.objects.create(
        principal=principal or make_user(f"p{uuid.uuid4().hex[:8]}"),
        action_type="noop.echo",
        action_version=1,
        idempotency_key=uuid.uuid4().hex,
        request_hash="x",
        targets=[],
    )


# --- 1. one resource, two racers --------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_concurrent_acquire_of_one_resource_has_exactly_one_winner():
    for round_ in range(10):
        resource = f"environment:{100 + round_}"  # fresh: also races the fence-row insert
        a, b = make_op(), make_op()
        out = race(
            partial(leases.acquire, a, [resource], TTL),
            partial(leases.acquire, b, [resource], TTL),
        )
        assert sorted(kind for kind, _ in out) == ["err", "ok"], out
        (error,) = [value for kind, value in out if kind == "err"]
        assert isinstance(error, leases.LeaseConflict)
        assert ResourceLease.objects.filter(resource=resource, released_at=None).count() == 1
        assert ResourceFence.objects.get(resource=resource).generation == 1


# --- 2. different orders, no deadlock -----------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_overlapping_sets_in_different_orders_never_deadlock():
    for round_ in range(20):
        names = [f"host:r{round_}-{i:02d}" for i in range(40)]
        # Overlap on names 10..29 given in opposite orders; every fifth round is disjoint.
        disjoint = round_ % 5 == 4
        first = names[:20] if disjoint else names[:30]
        second = list(reversed(names[20:] if disjoint else names[10:]))
        a, b = make_op(), make_op()
        out = race(
            partial(leases.acquire, a, first, TTL),
            partial(leases.acquire, b, second, TTL),
        )
        for kind, value in out:
            if kind == "err":
                # Anything else, notably OperationalError caused by DeadlockDetected, fails here.
                assert isinstance(value, leases.LeaseConflict), repr(value)
        winners = [kind for kind, _ in out].count("ok")
        assert winners == (2 if disjoint else 1), out
        # No partial acquisition: every lease belongs to a winner and the sets are whole.
        held = ResourceLease.objects.filter(resource__in=names, released_at=None)
        assert held.count() == sum(
            len(s) for s, (k, _) in zip((first, second), out, strict=True) if k == "ok"
        )


# --- 3. generations -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_generation_strictly_increases_across_cycles_and_is_never_reused():
    seen = []
    for _ in range(3):
        for op in (make_op(), make_op()):
            seen.append(leases.acquire(op, [R1], TTL)[R1])
            leases.release(op)
    assert seen == [1, 2, 3, 4, 5, 6]
    assert ResourceFence.objects.get(resource=R1).generation == 6
    assert (
        sorted(ResourceLease.objects.filter(resource=R1).values_list("generation", flat=True))
        == seen
    )
    with pytest.raises(IntegrityError), transaction.atomic():  # the database refuses reuse
        ResourceLease.objects.create(
            resource=R1, operation=make_op(), generation=3, acquired_at=timezone.now(),
            expires_at=timezone.now(), released_at=timezone.now(),
        )  # fmt: skip


# --- 4. all or nothing --------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_conflict_on_one_resource_leaves_the_others_unleased():
    holder, other = make_op(), make_op()
    leases.acquire(holder, [R2], TTL)
    with pytest.raises(leases.LeaseConflict) as caught:
        leases.acquire(other, [R3, R2, R1], TTL)
    assert caught.value.resources == [R2]
    assert not ResourceLease.objects.filter(operation=other).exists()
    assert ResourceFence.objects.filter(resource__in=[R1, R3]).filter(generation__gt=0).count() == 0
    assert leases.acquire(other, [R1, R3], TTL) == {R1: 1, R3: 1}  # the rest were never taken


# --- 5. expiry, reconciliation, audit -----------------------------------------------------------


@pytest.mark.django_db
def test_expired_lease_needs_reconciliation_until_an_administrator_clears_it():
    old, new = make_op(), make_op()
    t0 = timezone.now()
    leases.acquire(old, [R1, R2], TTL, now=t0)
    leases.acquire(make_op(), [R3], timedelta(hours=1), now=t0)

    assert leases.expire_leases(t0 + timedelta(minutes=4)) == 0  # not yet
    assert leases.expire_leases(t0 + timedelta(minutes=6)) == 2
    assert leases.expire_leases(t0 + timedelta(minutes=6)) == 0  # idempotent
    fence = ResourceFence.objects.get(resource=R1)
    assert fence.needs_reconciliation
    assert fence.reconciliation_reason == f"lease expired for operation {old.pk}"
    assert not ResourceFence.objects.get(resource=R3).needs_reconciliation
    assert leases.check_fence(R1, 1) is False  # the old holder is fenced out

    with pytest.raises(leases.LeaseConflict):  # blocked, and all-or-nothing
        leases.acquire(new, [R1, R3 + "0"], TTL)
    assert not ResourceLease.objects.filter(operation=new).exists()
    with pytest.raises(leases.LeaseConflict):  # even the expired holder itself
        leases.acquire(old, [R1], TTL)

    developer = make_user("dev")
    with pytest.raises(PermissionDenied):
        leases.reconcile(developer, R1, "looked fine")
    denied = AuditEvent.objects.get(action="lease.reconciled")
    assert denied.outcome == AuditEvent.Outcome.DENIED and denied.actor == developer
    assert ResourceFence.objects.get(resource=R1).needs_reconciliation

    admin = make_admin()
    with pytest.raises(ValidationError):
        leases.reconcile(admin, R1, "   ")
    with pytest.raises(ValidationError):
        leases.reconcile(admin, R3, "never expired")
    leases.reconcile(admin, R1, "agent confirmed no change applied")
    assert not ResourceFence.objects.get(resource=R1).needs_reconciliation
    assert leases.acquire(new, [R1], TTL) == {R1: 2}  # generation continues, never reused

    expired = AuditEvent.objects.filter(action="lease.expired")
    assert expired.count() == 2
    event = expired.get(target_id=str(ResourceLease.objects.get(resource=R1, generation=1).pk))
    assert event.actor == system_actor()
    assert event.detail == {"resource": R1, "operation_id": str(old.pk), "generation": 1}
    ok = AuditEvent.objects.get(action="lease.reconciled", outcome=AuditEvent.Outcome.SUCCESS)
    assert ok.actor == admin
    assert ok.detail == {
        "resource": R1, "generation": 1, "note": "agent confirmed no change applied",
    }  # fmt: skip


# --- 6. idempotent re-acquire -------------------------------------------------------------------


@pytest.mark.django_db
def test_the_same_operation_reacquiring_gets_its_existing_generations():
    op, rival = make_op(), make_op()
    first = leases.acquire(op, [R1, R2], TTL)
    assert leases.acquire(op, [R2, R1], TTL) == first
    assert leases.acquire(op, [R1, R3], TTL) == {R1: 1, R3: 1}  # tops up the missing one
    assert ResourceLease.objects.filter(operation=op).count() == 3
    assert ResourceFence.objects.get(resource=R1).generation == 1
    with pytest.raises(leases.LeaseConflict):
        leases.acquire(rival, [R3], TTL)
    assert leases.release(op, [R3]) == 1  # partial release
    assert leases.acquire(rival, [R3], TTL) == {R3: 2}
    assert leases.release(op) == 2
    assert leases.release(op) == 0


# --- 7. check_fence -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_check_fence_accepts_only_the_current_holder():
    a, b = make_op(), make_op()
    gen_a = leases.acquire(a, [R1], TTL)[R1]
    assert leases.check_fence(R1, gen_a) is True
    assert leases.check_fence(R1, gen_a + 1) is False
    assert leases.check_fence(R2, 1) is False  # unknown resource
    leases.release(a)
    assert leases.check_fence(R1, gen_a) is False  # released
    gen_b = leases.acquire(b, [R1], TTL)[R1]
    assert gen_b > gen_a
    assert leases.check_fence(R1, gen_a) is False  # stale generation
    assert leases.check_fence(R1, gen_b) is True


@pytest.mark.django_db
def test_check_fence_fails_closed_past_expiry_before_the_sweep():
    gen = leases.acquire(make_op(), [R1], TTL)[R1]
    ResourceLease.objects.filter(resource=R1).update(expires_at=timezone.now())
    assert leases.check_fence(R1, gen) is False  # expire_leases has not run yet


# --- helpers ------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_resource_identity_is_canonical_and_validated(world):  # noqa: F811
    env = world.envs["A1-stg"]
    assert leases.resource_id(env) == f"environment:{env.pk}"
    assert leases.resource_id(world.a1) == f"project:{world.a1.pk}"
    row = OperationTarget(operation=make_op(), target_environment=env, client=world.a)
    assert leases.resource_id(row) == f"environment:{env.pk}"
    assert leases.canonical_resources(["host:b.example", "host:a", "host:a"]) == [
        "host:a", "host:b.example",
    ]  # fmt: skip
    for bad in ("", "environment", "environment:", "Environment:1", "a:b c", "x:é", "a:1\n"):
        with pytest.raises(ValidationError):
            leases.canonical_resources([bad])
    with pytest.raises(ValidationError):
        leases.canonical_resources([])
    with pytest.raises(ValidationError):
        leases.acquire(make_op(), [R1], timedelta(0))
