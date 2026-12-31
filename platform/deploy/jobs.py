"""The work this module brings to the workers (`base/runner/worker.py`): the check of a deploy.
Its questions run through the shared `run_agent_task`. Safe to repeat."""

from typing import Any

from django.db import transaction
from temporalio import activity

from base.runner.errors import _db, _non_retryable
from deploy import checking
from deploy.actions import CHECK
from deploy.job_workflows import DeployCheckWorkflow
from fleet.agents import steps
from fleet.operations import services
from fleet.operations.models import Operation
from workflows.activities import S, _lock

SHOWN = ("step_id", "task_type", "args", "resource", "host_id")


def _running(operation_id: str) -> Operation:
    operation = Operation.objects.get(pk=operation_id)
    if operation.action_type != CHECK or operation.state != S.RUNNING:
        raise _non_retryable(f"not a deploy check that runs: {operation.state}")
    return operation


@activity.defn(name="deploy_begin_check")
@_db
def begin_check(operation_id: str) -> dict[str, Any] | None:
    """queued -> running (once) and the planned step: the check of the server."""
    with transaction.atomic():
        operation = _lock(operation_id)
        if operation.action_type != CHECK:
            raise _non_retryable("not a deploy check")
        if operation.state == S.QUEUED:
            operation = services.transition(operation, S.RUNNING)
        elif operation.state != S.RUNNING:
            raise _non_retryable(f"operation is {operation.state}, not queued")
        step = steps.planned(operation)[0]
    return {key: step[key] for key in SHOWN}


@activity.defn(name="deploy_next_step")
@_db
def next_step(operation_id: str) -> dict[str, Any]:
    return checking.next_step(_running(operation_id))


@activity.defn(name="deploy_close_check")
@_db
def close_check(operation_id: str) -> str:
    return checking.close(_running(operation_id))


WORKFLOWS: list[type] = [DeployCheckWorkflow]
ACTIVITIES = [begin_check, next_step, close_check]
