"""A5 / decision 0026: the lease sweep is a Temporal Schedule, created by the worker and run every
minute by it. These tests use the real dev Temporal server and a real worker, and the second
and third go on to the host: a holder whose lease the sweep ended is fenced out by the agent.

The schedule is global to the Temporal namespace and sweeps whatever database its worker uses, so
these tests are the only ones that ask a worker for it (`dispatcher_env` switches it off), delete
it before and after, and must not run alongside another pytest run against the same server.
"""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from temporalio.client import ScheduleActionStartWorkflow, ScheduleOverlapPolicy

from base.audit.models import AuditEvent
from base.tests.a5_harness import make_worker, platform, wait_until
from base.tests.outbox_helpers import admin_and_client, committed, run_async, temporal
from fleet.agents.models import Agent as AgentRow
from fleet.agents.models import AgentTask
from fleet.agents.tasks import issue_task
from fleet.operations import leases
from fleet.operations.models import Operation, ResourceFence, ResourceLease
from fleet.tests.a5_harness import make_agent
from fleet.tests.agents_helpers import make_operation
from workflows.sweep import INTERVAL, SCHEDULE_ID, LeaseSweepWorkflow

pytestmark = pytest.mark.integration
admin_and_client = admin_and_client  # fixtures, imported for pytest to find
make_agent, make_worker, platform = make_agent, make_worker, platform

WITH_SCHEDULE = {"SHISO_LEASE_SWEEP_SCHEDULE": "1"}
R = "host:1"


def delete_schedule() -> None:
    try:
        run_async(temporal().get_schedule_handle(SCHEDULE_ID).delete())
    except Exception:  # not there
        pass


@pytest.fixture
def no_schedule() -> Iterator[None]:
    delete_schedule()
    yield
    delete_schedule()


def describe() -> Any:
    return run_async(temporal().get_schedule_handle(SCHEDULE_ID).describe())


def exists() -> bool:
    try:
        describe()
        return True
    except Exception:
        return False


def expired_lease(resource: str = R) -> tuple[Operation, int]:
    """A lease that ran out without being released: its holder is gone or partitioned."""
    operation = make_operation()
    generation = leases.acquire(operation, [resource], timedelta(minutes=20))[resource]
    ResourceLease.objects.filter(resource=resource, released_at=None).update(
        expires_at=timezone.now() - timedelta(seconds=5)
    )
    return operation, generation


@committed
def test_the_worker_creates_the_schedule_and_every_start_brings_it_back_to_the_definition(
    no_schedule, make_worker
):
    assert not exists()
    first = make_worker(**WITH_SCHEDULE)
    wait_until(exists, "the worker to create the schedule", 60)
    info = describe().schedule
    assert info.spec.intervals[0].every == INTERVAL == timedelta(minutes=1)
    assert isinstance(info.action, ScheduleActionStartWorkflow)
    assert info.action.workflow == LeaseSweepWorkflow.__name__
    assert info.policy.overlap == ScheduleOverlapPolicy.SKIP and not info.state.paused

    # someone edits it (a slower interval); the next worker start puts it right, without error
    def slower(update: Any) -> Any:
        from temporalio.client import ScheduleIntervalSpec, ScheduleSpec, ScheduleUpdate

        schedule = update.description.schedule
        schedule.spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))])
        return ScheduleUpdate(schedule=schedule)

    run_async(temporal().get_schedule_handle(SCHEDULE_ID).update(slower))
    assert describe().schedule.spec.intervals[0].every == timedelta(hours=1)
    first.stop()
    make_worker(**WITH_SCHEDULE)
    wait_until(
        lambda: describe().schedule.spec.intervals[0].every == INTERVAL, "the schedule restored", 60
    )


@committed
def test_a_worker_started_without_the_setting_leaves_no_schedule(no_schedule, make_worker):
    make_worker()  # the default of the tests: SHISO_LEASE_SWEEP_SCHEDULE=0
    import time

    time.sleep(8)
    assert not exists()


@committed
def test_an_expired_lease_is_swept_by_the_schedule_within_its_interval(no_schedule, make_worker):
    operation, generation = expired_lease()
    assert not ResourceFence.objects.get(resource=R).needs_reconciliation  # nothing has swept yet
    make_worker(**WITH_SCHEDULE)  # nobody calls expire_leases here: only the schedule can
    wait_until(
        lambda: ResourceLease.objects.get(resource=R).released_at is not None,
        "the schedule's sweep (every minute)",
        100,
    )
    fence = ResourceFence.objects.get(resource=R)
    assert fence.needs_reconciliation and str(operation.pk) in fence.reconciliation_reason
    assert not leases.check_fence(R, generation)
    event = AuditEvent.objects.get(action="lease.expired")
    assert event.detail["resource"] == R and event.detail["generation"] == generation


@committed
def test_lease_expiry_by_the_schedule_fences_the_old_holder_on_the_host(
    no_schedule, admin_and_client, make_agent, make_worker
):
    admin, _ = admin_and_client
    agent = make_agent()
    row = AgentRow.objects.get(pk=agent.agent_id)

    def task_for(operation: Operation, generation: int, name: str) -> AgentTask:
        return issue_task(
            agent=row, operation=operation, step_id="step-1", type="noop.marker", type_version=1,
            args={"name": name}, resource=R, fencing_generation=generation,
            authority_ref="approval:1", ttl=timedelta(minutes=15),
        )  # fmt: skip

    # The old holder's task exists, and its agent has not heard of it: a partition.
    old_op, old_generation = expired_lease()
    old = task_for(old_op, old_generation, "old")
    AgentTask.objects.filter(pk=old.pk).update(last_offered_at=timezone.now())  # held back
    make_worker(**WITH_SCHEDULE)
    wait_until(exists, "the schedule", 60)
    run_async(temporal().get_schedule_handle(SCHEDULE_ID).trigger())  # do not wait for the minute
    wait_until(
        lambda: ResourceFence.objects.get(resource=R).needs_reconciliation,
        "the sweep to end the lease",
        90,
    )
    assert not leases.check_fence(R, old_generation)  # the platform refuses the old generation

    # An administrator reconciles; the resource goes to a new holder with a higher generation.
    leases.reconcile(admin, R, "the old holder was partitioned; nothing was running")
    new_op = make_operation()
    new_generation = leases.acquire(new_op, [R], timedelta(minutes=20))[R]
    assert new_generation == old_generation + 1
    new = task_for(new_op, new_generation, "new")
    agent.start()
    wait_until(lambda: AgentTask.objects.get(pk=new.pk).state == "succeeded", "the new task", 90)
    assert agent.marker("new") == str(new.pk)

    # The partition heals: the old task finally reaches the host, which has seen the higher one.
    AgentTask.objects.filter(pk=old.pk).update(last_offered_at=None)
    wait_until(lambda: AgentTask.objects.get(pk=old.pk).state == "rejected", "the old task", 90)
    old.refresh_from_db()
    (result,) = old.results.all()
    assert (result.state, result.error_code) == ("rejected", "stale_fence")  # refused by the host
    assert result.fence == "stale"  # and stale at acceptance on the platform too
    assert (old.status, old.attention_reason) == ("needs_attention", "stale_fence")
    assert agent.marker("old") is None and agent.runs("old") == []  # it never ran
    assert agent.runs("new") != []
