"""Helpers moved out of test_a5_workflow.py (MOD1 part 4b)."""

import uuid
from typing import Any

from base.tests.outbox_helpers import dispatch_once
from base.tests.outbox_helpers import workflow_ids as workflow_ids
from fleet.agents.models import AgentTask
from fleet.operations import approvals, services
from fleet.operations.models import Operation

from .outbox_helpers import workflow_id_of


def start_agent_operation(
    admin: Any, client: Any, agent: Any, workflow_ids: list[str], **arguments: Any
) -> tuple[Operation, str]:
    """An approved agent.noop_marker operation, handed to Temporal by the real dispatcher."""
    operation, created = services.create_operation(
        admin,
        action_type="agent.noop_marker",
        action_version=1,
        targets=[{"type": "host", "id": agent.host.pk}],
        arguments={"name": "m1", **arguments},
        idempotency_key=uuid.uuid4().hex,
    )
    assert created
    approvals.approve_operation(admin, operation, 1)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    assert dispatch_once().returncode == 0  # the start, then the approval signal
    return operation, workflow_id


def the_task(operation: Operation) -> AgentTask:
    return AgentTask.objects.get(operation=operation)
