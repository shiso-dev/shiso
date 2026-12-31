"""A5, platform side without processes: binding a step to the host's agent under a lease, the
verdict the workflow reads, and what result acceptance does with a stale fence."""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from base.audit.models import AuditEvent
from base.tests.outbox_helpers import admin_and_client
from fleet.agents import steps
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.agents.tasks import record_result
from fleet.operations import leases, services
from fleet.operations.actions import ACTIONS, agent_step
from fleet.operations.models import Operation, ResourceFence, ResourceLease

from .a5_steps_helpers import body
from .agents_helpers import make_agent, make_task
from .u6b1_retry_helpers import agent_operation

pytestmark = pytest.mark.django_db
admin_and_client = admin_and_client  # the fixture, imported for pytest to find



def report(task: AgentTask, *states: str, **kw: Any) -> None:
    """The agent reporting states in order, as record_result accepts them."""
    for seq, state in enumerate(states, start=1):
        last = state == states[-1]
        output = {"ok": 1} if state == "succeeded" else None
        record_result(
            task.agent, str(task.pk),
            body(task, state, seq, output=output, error_code=kw.get("error_code") if last else None),  # noqa: E501
        )  # fmt: skip


def marker(admin: Any, agent: Any = None) -> tuple[Operation, dict[str, Any]]:
    """An approved operation on an agent's host, and the one step of its plan."""
    agent = agent or make_agent()[0]
    operation = agent_operation(admin, agent.host)
    return operation, agent_step(operation.targets, {"name": "m1"})


def step_task(admin: Any) -> tuple[AgentTask, Operation]:
    operation, step = marker(admin)
    return steps.ensure_task(operation, **step), operation


# --- the action ---


@pytest.mark.parametrize(
    "arguments",
    [
        {"name": "m1"},
        {"name": "a_b-c", "sleep_ms": 0},
        {"name": "m", "sleep_ms": 120000},
    ],
)
def test_the_agent_action_accepts_its_arguments(arguments):
    assert ACTIONS["agent.noop_marker"].validate(arguments) == arguments


@pytest.mark.parametrize(
    "arguments",
    [
        None, "x", {}, {"host_id": 3}, {"host_id": 3, "name": "m"},  # the host is a target now
        {"name": "../x"}, {"name": "UPPER"}, {"name": ""}, {"name": "a" * 33},
        {"name": "m", "sleep_ms": -1}, {"name": "m", "sleep_ms": 120001},
        {"name": "m", "sleep_ms": 1.5}, {"name": "m", "extra": 1},
    ],
)  # fmt: skip
def test_the_agent_action_refuses_anything_else(arguments):
    with pytest.raises(ValidationError):
        ACTIONS["agent.noop_marker"].validate(arguments)


def test_the_step_names_the_host_as_the_resource():
    step = agent_step([{"type": "host", "id": 3}], {"name": "m1", "sleep_ms": 5})
    assert step == {
        "step_id": "step-1", "task_type": "noop.marker", "args": {"name": "m1", "sleep_ms": 5},
        "resource": "host:3", "host_id": 3,
    }  # fmt: skip


# --- ensure_task ---


def test_the_task_is_bound_to_the_hosts_active_agent_with_the_lease_generation(admin_and_client):
    admin, _ = admin_and_client
    agent, _ = make_agent()
    operation, step = marker(admin, agent)
    task = steps.ensure_task(operation, **step)
    lease = ResourceLease.objects.get(resource=step["resource"], released_at=None)
    assert (task.agent_id, task.operation_id) == (agent.pk, operation.pk)
    assert task.resource == f"host:{agent.host_id}"
    assert task.fencing_generation == lease.generation == 1
    assert task.authority_ref == f"approval:{operation.approvals.get().pk}"
    assert lease.expires_at - timezone.now() > steps.task_ttl()  # outlives the task and its report
    assert task.expires_at - task.issued_at == steps.task_ttl()


def test_ensuring_twice_finds_the_same_task_and_does_not_lease_again(admin_and_client):
    operation, step = marker(admin_and_client[0])
    first = steps.ensure_task(operation, **step)
    again = steps.ensure_task(operation, **step)
    assert first.pk == again.pk and AgentTask.objects.count() == 1
    assert ResourceLease.objects.filter(resource=step["resource"]).count() == 1


def test_the_database_allows_one_task_per_step(admin_and_client):
    task, operation = step_task(admin_and_client[0])
    with pytest.raises(IntegrityError), transaction.atomic():
        make_task(task.agent, type="noop.marker", generation=1, operation=operation)  # step-1 again


def test_a_resource_held_by_another_operation_is_a_conflict_not_a_second_task(admin_and_client):
    admin, _ = admin_and_client
    agent, _ = make_agent()
    first, step = marker(admin, agent)
    steps.ensure_task(first, **step)
    other, step = marker(admin, agent)
    with pytest.raises(leases.LeaseConflict):
        steps.ensure_task(other, **step)
    assert AgentTask.objects.count() == 1


def test_a_host_without_an_active_agent_and_an_unapproved_operation_are_refused(admin_and_client):
    admin, _ = admin_and_client
    agent, _ = make_agent()
    operation, step = marker(admin, agent)
    agent.revoked_at = timezone.now()
    agent.save()
    with pytest.raises(ValidationError, match="no active agent"):
        steps.ensure_task(operation, **step)
    live, _ = make_agent()
    plain, _ = services.create_operation(
        admin, action_type="agent.noop_marker", action_version=1, arguments={"name": "m1"},
        targets=[{"type": "host", "id": live.host_id}], idempotency_key="never-approved",
    )  # fmt: skip
    with pytest.raises(ValidationError, match="approval"):
        steps.ensure_task(plain, **agent_step(plain.targets, {"name": "m1"}))
    assert not ResourceLease.objects.exists()  # nothing was leased for any refusal


# --- result acceptance and the verdict ---


def test_a_current_result_is_a_success_and_releases_the_lease(admin_and_client):
    task, operation = step_task(admin_and_client[0])
    assert steps.verdict(task).outcome == "waiting"
    report(task, "accepted", "started", "succeeded")
    assert set(task.results.values_list("fence", flat=True)) == {"current"}
    v = steps.verdict(task)
    assert (v.outcome, v.output) == ("succeeded", {"ok": 1})
    steps.release_if_clean(task, v)
    assert not ResourceLease.objects.filter(resource=task.resource, released_at=None).exists()


def test_a_stale_result_is_stored_flagged_and_never_a_success(admin_and_client):
    task, operation = step_task(admin_and_client[0])
    report(task, "accepted", "started")
    ResourceLease.objects.filter(resource=task.resource).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert leases.expire_leases() == 1
    record_result(task.agent, str(task.pk), body(task, "succeeded", 3, output={"ok": 1}))
    last = task.results.get(state="succeeded")
    assert last.fence == AgentTaskResult.Fence.STALE and last.output == {"ok": 1}  # stored as sent
    task.refresh_from_db()
    assert (task.state, task.status, task.attention_reason) == (
        "succeeded", "needs_attention", "stale_fence",
    )  # fmt: skip
    v = steps.verdict(task)
    assert (v.outcome, v.reason) == ("needs_attention", "stale_fence")
    steps.release_if_clean(task, v)
    assert AuditEvent.objects.filter(action="agent_task.needs_attention").count() == 1
    # the lease stayed expired and the resource is flagged: a person reconciles it
    assert ResourceFence.objects.get(resource=task.resource).needs_reconciliation


def test_a_repeated_result_is_a_duplicate_and_keeps_its_first_fence(admin_and_client):
    task, _ = step_task(admin_and_client[0])
    first = record_result(task.agent, str(task.pk), body(task, "accepted", 1))
    ResourceLease.objects.filter(resource=task.resource).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    again = record_result(task.agent, str(task.pk), body(task, "accepted", 1))
    assert first == ("recorded", "current") and again == ("duplicate", "current")
    assert task.results.count() == 1


def test_interrupted_and_a_host_side_stale_rejection_are_needs_attention(admin_and_client):
    interrupted, _ = step_task(admin_and_client[0])
    report(interrupted, "accepted", "started", "failed", error_code="interrupted")
    v = steps.verdict(interrupted)
    assert (v.outcome, v.reason) == ("needs_attention", "interrupted")
    steps.release_if_clean(interrupted, v)
    kept = ResourceLease.objects.filter(resource=interrupted.resource, released_at=None)
    assert kept.exists()

    ahead, _ = step_task(admin_and_client[0])
    report(ahead, "accepted", "rejected", error_code="stale_fence")
    v = steps.verdict(ahead)
    assert (v.outcome, v.reason) == ("needs_attention", "stale_fence")


def test_clean_failures_and_rejections_are_failed_and_release_the_lease(admin_and_client):
    failed, _ = step_task(admin_and_client[0])
    report(failed, "accepted", "started", "failed", error_code="execution_error")
    v = steps.verdict(failed)
    assert v.outcome == "failed" and "execution_error" in v.reason
    steps.release_if_clean(failed, v)
    assert not ResourceLease.objects.filter(resource=failed.resource, released_at=None).exists()

    rejected, _ = step_task(admin_and_client[0])
    report(rejected, "rejected", error_code="expired")
    assert steps.verdict(rejected).outcome == "failed"


def test_past_the_deadline_a_task_nobody_asked_for_fails_and_one_that_was_offered_needs_attention(
    admin_and_client,
):
    never, _ = step_task(admin_and_client[0])
    after = timedelta(seconds=1) + steps.RESULT_GRACE
    assert steps.verdict(never, never.expires_at + after).outcome == "failed"

    offered, _ = step_task(admin_and_client[0])
    AgentTask.objects.filter(pk=offered.pk).update(last_offered_at=timezone.now())
    assert steps.verdict(offered).outcome == "waiting"  # before the deadline: keep waiting
    v = steps.verdict(offered, offered.expires_at + after)
    assert (v.outcome, v.reason) == ("needs_attention", "no_result")
    offered.refresh_from_db()
    assert offered.needs_attention and offered.attention_reason == "no_result"


def test_another_agent_cannot_report_a_task_it_was_not_given(admin_and_client):
    from base.tests.agents_helpers import error_of

    task, _ = step_task(admin_and_client[0])
    _, intruder = make_agent()
    response = intruder.post(f"/agent/v1/tasks/{task.pk}/result", body(task, "accepted", 1))
    error_of(response, 404, "task_not_found")
    assert not task.results.exists()
    unknown = intruder.post(f"/agent/v1/tasks/{uuid.uuid4()}/result", body(task, "accepted", 1))
    error_of(unknown, 404, "task_not_found")
