"""Helpers moved out of test_u6b1_retry.py (MOD1 part 4b)."""

import uuid
from datetime import timedelta
from typing import Any

from django.utils import timezone

from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import approvals, leases, services
from fleet.operations.actions import agent_step
from fleet.operations.models import ResourceLease

from .agents_helpers import make_agent


def agent_operation(admin: Any, host: Any) -> Any:
    operation, _ = services.create_operation(
        admin,
        action_type="agent.noop_marker",
        action_version=1,
        targets=[{"type": "host", "id": host.pk}],
        arguments={"name": "m1"},
        idempotency_key=uuid.uuid4().hex,
    )
    approvals.approve_operation(admin, operation, 1)
    services.transition(operation, "running")
    return operation


def with_task(admin: Any, offered: bool = True) -> tuple[Any, Any]:
    """A running agent operation with its step's task made, as `run_agent_task` makes it."""
    agent, _ = make_agent()
    operation = agent_operation(admin, agent.host)
    step = agent_step(operation.targets, {"name": "m1"})
    task = steps.ensure_task(
        operation, step_id=step["step_id"], host_id=step["host_id"],
        task_type=step["task_type"], args=step["args"], resource=step["resource"],
    )  # fmt: skip
    if offered:
        AgentTask.objects.filter(pk=task.pk).update(last_offered_at=timezone.now())
    return operation, AgentTask.objects.get(pk=task.pk)


def stuck(operation: Any) -> Any:
    services.transition(operation, "needs_attention")
    return operation


def blocked(admin: Any) -> tuple[Any, Any]:
    """A stuck operation whose lease expired, so its resource awaits reconciliation."""
    operation, task = with_task(admin)
    ResourceLease.objects.filter(operation=operation).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert leases.expire_leases() == 1
    return stuck(operation), task.resource
