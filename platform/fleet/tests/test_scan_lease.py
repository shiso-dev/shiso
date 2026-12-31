"""MR6 (OPS-2): a read-only step takes no lease, so a lost scan cannot block its server.

Interface these tests fix:
- `steps.ensure_task` for a type in `OBSERVATION_TYPES` leases nothing and issues the task with
  `fencing_generation` 0 (agent-v1.md: observations are not fenced);
- an observation reported `failed` with `error_code` `interrupted` is a plain failure: not
  `needs_attention`, no audit row, verdict `failed`; a mutation reported the same stays flagged.
"""

from typing import Any

import pytest

from base.audit.models import AuditEvent
from base.tests.outbox_helpers import admin_and_client
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.agents.tasks import OBSERVATION_TYPES, record_result
from fleet.operations import leases
from fleet.operations.models import Operation, ResourceFence, ResourceLease

from .a5_steps_helpers import approved_operation, approved_step, body
from .agents_helpers import make_agent

pytestmark = pytest.mark.django_db
admin_and_client = admin_and_client  # the fixture, imported for pytest to find

R = "host:7"
OBSERVATIONS = sorted(OBSERVATION_TYPES)


def observe(admin: Any, target: Any, task_type: str = "discover.systemd") -> AgentTask:
    agent, _ = make_agent()
    step: dict[str, Any] = {"step_id": "step-1", "host_id": agent.host_id, "task_type": task_type,
                            "args": {}, "resource": R}  # fmt: skip
    return steps.ensure_task(approved_step(admin, target, **step), **step)  # fmt: skip


def interrupt(task: AgentTask) -> None:
    for seq, state in enumerate(("accepted", "started", "failed"), start=1):
        record_result(
            task.agent, str(task.pk),
            body(task, state, seq, error_code="interrupted" if state == "failed" else None),
        )  # fmt: skip


@pytest.mark.parametrize("task_type", OBSERVATIONS)
def test_an_observation_step_takes_no_lease_and_is_issued_generation_0(admin_and_client, task_type):
    admin, target = admin_and_client
    task = observe(admin, target, task_type)
    assert task.fencing_generation == 0
    assert not ResourceLease.objects.exists()
    assert not ResourceFence.objects.exists()


def test_an_observation_is_not_blocked_by_another_operations_lease(admin_and_client):
    admin, target = admin_and_client
    other = Operation.objects.get(pk=approved_operation(admin, target).pk)
    leases.acquire(other, [R], steps.task_ttl())  # an unrelated operation holds the host
    task = observe(admin, target)
    assert task.fencing_generation == 0
    assert ResourceLease.objects.get(resource=R, released_at=None).operation_id == other.pk


def test_an_observation_is_not_blocked_by_a_host_awaiting_reconciliation(admin_and_client):
    ResourceFence.objects.create(resource=R, needs_reconciliation=True)  # what a lost scan left
    task = observe(*admin_and_client)
    assert task.fencing_generation == 0


def test_a_mutation_still_takes_the_lease(admin_and_client):
    admin, target = admin_and_client
    agent, _ = make_agent()
    step: dict[str, Any] = {
        "step_id": "step-1",
        "host_id": agent.host_id,
        "task_type": "noop.marker",
        "args": {"name": "m"},
        "resource": R,
    }
    task = steps.ensure_task(approved_step(admin, target, **step), **step)
    assert task.fencing_generation == 1
    assert ResourceLease.objects.filter(resource=R, released_at=None).count() == 1


def test_an_interrupted_observation_is_a_plain_failure(admin_and_client):
    task = observe(*admin_and_client)
    interrupt(task)
    task.refresh_from_db()
    v = steps.verdict(task)
    assert (task.needs_attention, v.outcome) == (False, "failed")
    assert v.reason == "failed: interrupted"
    assert not AuditEvent.objects.filter(action="agent_task.needs_attention").exists()


def test_an_interrupted_mutation_is_still_needs_attention(admin_and_client):
    admin, target = admin_and_client
    agent, _ = make_agent()
    step: dict[str, Any] = {
        "step_id": "step-1",
        "host_id": agent.host_id,
        "task_type": "noop.marker",
        "args": {"name": "m"},
        "resource": R,
    }
    task = steps.ensure_task(approved_step(admin, target, **step), **step)
    interrupt(task)
    v = steps.verdict(task)
    assert (v.outcome, v.reason) == ("needs_attention", "interrupted")


def test_a_lost_scan_leaves_the_next_scan_free_to_run(admin_and_client):
    admin, target = admin_and_client
    interrupt(observe(admin, target))
    agent, _ = make_agent()
    step: dict[str, Any] = {"step_id": "step-1", "host_id": agent.host_id,
                            "task_type": "discover.systemd", "args": {}, "resource": R}  # fmt: skip
    # the next 15-minute scan, a new operation, same host
    again = steps.ensure_task(approved_step(admin, target, **step), **step)  # fmt: skip
    assert again.fencing_generation == 0
