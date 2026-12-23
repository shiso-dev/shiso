"""Activities for OperationWorkflow. Django ORM is allowed here, not in the workflow module.

They are synchronous and run in the worker's thread pool, so every call closes stale database
connections around itself. Permission/validation failures become non-retryable errors; database
outages stay retryable. Each activity is safe to repeat: begin_execution and finish check the state
first, and run_action writes `Operation.result` only while it is empty.
"""

import time
from collections.abc import Callable
from typing import Any

from django.core.exceptions import ValidationError
from django.db import close_old_connections, transaction
from django.utils import timezone
from temporalio import activity
from temporalio.exceptions import ApplicationError

from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_secrets
from base.runner import runs
from base.runner.errors import _db as _db
from base.runner.errors import _non_retryable as _non_retryable
from discovery.ingest import record_service_state
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import approvals, leases, services
from fleet.operations.actions import ACTIONS, agent_step, needs_approval
from fleet.operations.leases import LeaseConflict
from fleet.operations.models import Approval, Operation
from fleet.schedules import LEASE_SWEEP
from workflows.operation import MAX_ID, MAX_REASON

S = Operation.State
AGENT_POLL_SECONDS = 1.0


def _lock(operation_id: str) -> Operation:  # call inside transaction.atomic
    return Operation.objects.select_for_update().get(pk=operation_id)


def _judge(operation: Operation, approval_id: int) -> str:
    """'' when this approval lets the operation run now, else the reason it does not. An operation
    that needs no approval (non-production service control, 0170) is sent id 0 at creation."""
    if approval_id == 0 and not needs_approval(operation.action_type, operation.targets):
        return "" if operation.state == S.QUEUED else f"state_{operation.state}"
    approval = (
        Approval.objects.select_related("operation", "plan_revision", "approver")
        .filter(pk=approval_id, operation=operation)
        .first()
        if 0 < approval_id < MAX_ID
        else None
    )
    if approval is None:
        return "unknown_approval"  # forged id, or an approval of another operation
    if approval.invalidated_at is not None:
        return "invalidated"
    if approval.expires_at <= timezone.now():
        return "expired"
    if not approvals.approval_is_valid(approval):
        return "approver_not_authorised"  # also a stale plan revision, which always invalidates
    if operation.state != S.QUEUED:
        return f"state_{operation.state}"
    return ""


def _rejected(operation: Operation, reason: str, approval_id: int, event_id: int) -> str:
    """Call with the operation locked. One that was to run without an approval and needs one by now
    waits for it like any other, so the approvers find it in their list."""
    if (
        approval_id == 0
        and operation.state == S.QUEUED
        and approvals.current_valid_approval(operation) is None  # a forged id 0 takes nothing away
    ):
        services.transition(operation, S.WAITING_FOR_APPROVAL)
    audit.record(
        None,
        "workflow.signal_rejected",
        operation,
        client=services.audit_client(operation),
        outcome=AuditEvent.Outcome.DENIED,
        detail={"reason": reason, "approval_id": approval_id, "event_id": event_id},
    )
    return reason


@activity.defn(name="load_authority")
@_db
def load_authority(operation_id: str, approval_id: int, event_id: int) -> str:
    """Reload the approval from the database; '' = valid, otherwise the audited rejection reason."""
    with transaction.atomic():
        operation = _lock(operation_id)
        reason = _judge(operation, approval_id)
        return _rejected(operation, reason, approval_id, event_id) if reason else ""


@activity.defn(name="confirm_canceled")
@_db
def confirm_canceled(operation_id: str) -> bool:
    """True only if the database says the operation is canceled: a signal alone proves nothing."""
    return Operation.objects.filter(pk=operation_id, state=S.CANCELED).exists()


@activity.defn(name="begin_execution")
@_db
def begin_execution(operation_id: str, approval_id: int, event_id: int) -> str:
    """queued -> running, re-checking the approval under the row lock; '' or a rejection reason."""
    with transaction.atomic():
        operation = _lock(operation_id)
        if operation.state == S.RUNNING:
            return ""  # an earlier attempt committed before its acknowledgment was lost
        reason = _judge(operation, approval_id)
        if reason:
            return _rejected(operation, reason, approval_id, event_id)
        services.transition(operation, S.RUNNING)
    return ""


def _plan_that_holds(operation: Operation) -> list[dict[str, Any]]:
    """The planned effects, if planning again gives the same ones."""
    content = services.latest_revision(operation).content
    try:
        now = ACTIONS[operation.action_type].plan(
            operation.targets, content["arguments"], operation.principal
        )
    except ValidationError:
        now = []
    if now != content["effects"]:
        raise _non_retryable("The services of this environment changed since the plan. Ask again.")
    return now


def _service_steps(operation: Operation) -> list[dict[str, Any]]:
    """The planned steps, if the plan still holds, with every resource leased: a conflict stops the
    operation before the first service is touched. Safe to repeat, it finds its own leases."""
    now = _plan_that_holds(operation)
    try:
        leases.acquire(operation, [step["resource"] for step in now], steps.lease_ttl(len(now)))
    except LeaseConflict as exc:  # another operation holds one, or it awaits reconciliation: retry
        raise ApplicationError(str(exc)) from exc
    return [{k: v for k, v in step.items() if k != "effect"} for step in now]


def _planned_steps(operation: Operation) -> list[str]:
    """The ids of the operation's planned steps when it has several, else []."""
    revision = operation.plan_revisions.order_by("-number").first()
    effects = revision.content.get("effects", []) if revision else []
    ids = [e["step_id"] for e in effects if e["effect"] == "agent_task"]
    return ids if len(ids) > 1 else []


def _record_result(operation: Operation, task: AgentTask, output: dict[str, Any] | None) -> None:
    """Once per step: the operation's result, or its entry when the operation has several steps."""
    result = {"task_id": str(task.pk), "type": task.type, "output": output}
    if _planned_steps(operation):
        done = (operation.result or {}).get("steps", {})
        if task.step_id in done:
            return
        operation.result = {"steps": {**done, task.step_id: result}}
    elif operation.result is None:
        operation.result = result
    else:
        return
    operation.save(update_fields=["result", "updated_at"])


@activity.defn(name="run_action")
@_db
def run_action(operation_id: str) -> dict[str, Any] | None:
    """Do the action's effect in the worker (`noop.echo`), or, for an agent action, return the
    step the workflow must hand to `run_agent_task`, or {"steps": [...]} when there are several.
    The result is recorded in the workflow's history, so what the workflow does with it replays the
    same way."""
    with transaction.atomic():
        operation = _lock(operation_id)
        if operation.state != S.RUNNING:
            raise _non_retryable(f"operation is {operation.state}, not running")
        if operation.action_type == "agent.noop_marker":
            content = services.latest_revision(operation).content
            return agent_step(content["targets"], content["arguments"])
        if operation.action_type.startswith("core.service."):
            planned = _service_steps(operation)
            return planned[0] if len(planned) == 1 else {"steps": planned}
        if operation.result is not None:
            return None  # a retry: the effect already happened and is recorded
        if operation.action_type != "noop.echo":
            raise _non_retryable("unsupported action type")
        message = services.latest_revision(operation).content["arguments"]["message"]
        operation.result = {"echo": message}
        operation.save(update_fields=["result", "updated_at"])
        return None


def _needs_attention(operation: Operation, reason: str) -> None:
    """Running -> needs_attention, audited; call inside the transaction that locked it."""
    if operation.state == S.NEEDS_ATTENTION:
        return
    steps.release_unused(operation)
    services.transition(operation, S.NEEDS_ATTENTION)
    audit.record(
        system_actor(),
        "operation.needs_attention",
        operation,
        client=services.audit_client(operation),
        outcome=AuditEvent.Outcome.FAILED,
        detail={"reason": scrub_secrets(reason)[:MAX_REASON], **steps.service_results(operation)},
    )


@activity.defn(name="finish")
@_db
def finish(operation_id: str, outcome: str, reason: str) -> str:
    """Close the operation. `unsure` is for an agent step that broke after its task was offered:
    the effect may have happened, so it needs attention; if the task was never offered it is a
    plain failure. Returns the state it chose: needs_attention or failed."""
    with transaction.atomic():
        operation = _lock(operation_id)
        if operation.state in services.TERMINAL:
            return ""
        if outcome != "succeeded":
            steps.withdraw(operation)
        if outcome == "unsure":
            planned = _planned_steps(operation)
            done = list((operation.result or {}).get("steps", {})) if planned else []
            offered = AgentTask.objects.filter(operation=operation, last_offered_at__isnull=False)
            if offered.exclude(step_id__in=done).exists():
                _needs_attention(operation, reason)
                return "needs_attention"
            outcome = "failed"
        if outcome == "succeeded":
            recorded = operation.result
            if recorded is None or set(_planned_steps(operation)) - set(recorded.get("steps", {})):
                raise _non_retryable("no stored result; not reporting success")
            if operation.state == S.RUNNING:
                operation = services.transition(operation, S.VERIFYING)
            services.transition(operation, S.SUCCEEDED)
            if controlled := steps.service_results(operation):  # others change nothing on a server
                audit.record(
                    system_actor(),
                    "operation.succeeded",
                    operation,
                    client=services.audit_client(operation),
                    detail={"action_type": operation.action_type, **controlled},
                )
            return ""
        steps.release_unused(operation)
        services.transition(operation, S.FAILED)
        audit.record(
            system_actor(),
            "operation.failed",
            operation,
            client=services.audit_client(operation),
            outcome=AuditEvent.Outcome.FAILED,
            detail={
                "reason": scrub_secrets(reason)[:MAX_REASON],
                **steps.service_results(operation),
            },
        )
        return "failed"


@activity.defn(name="run_agent_task")
@_db
def run_agent_task(
    operation_id: str,
    step_id: str,
    task_type: str,
    args: dict[str, Any],
    resource: str,
    host_id: int,
) -> dict[str, str]:
    """Run one step on a host's agent and wait for its word (decision 0019: through the database,
    with Temporal heartbeats; nothing here is called from the web process).

    Leases the resource (a mutation only; an observation takes no lease), creates the step's task
    once (a retry finds it), then polls until the task is terminal, flagged, or past its deadline.
    Returns {"outcome": succeeded | failed | needs_attention, "reason"}. A result that is stale or
    whose outcome is unknown becomes
    needs_attention, never success; only a succeeded, current result stores `Operation.result` (one
    entry per step when the plan has several). A service then shows the state the agent read last,
    also after a failure.
    """
    operation = Operation.objects.get(pk=operation_id)
    if operation.state not in (S.RUNNING, S.NEEDS_ATTENTION):
        raise _non_retryable(f"operation is {operation.state}, not running")
    issued = AgentTask.objects.filter(operation=operation, step_id=step_id).exists()
    if task_type.startswith("core.service.") and not issued:  # a scan may have come in between
        _plan_that_holds(operation)
    try:
        task = steps.ensure_task(
            operation, step_id=step_id, host_id=host_id, task_type=task_type, args=args,
            resource=resource,
        )  # fmt: skip
    except LeaseConflict as exc:  # another operation holds it, or it awaits reconciliation: retry
        raise ApplicationError(str(exc)) from exc
    while True:
        close_old_connections()
        verdict = steps.verdict(task)
        if verdict.settled:
            break
        if activity.is_cancelled() or activity.is_worker_shutdown():
            raise ApplicationError("the worker is stopping; the next attempt resumes this task")
        activity.heartbeat(str(task.pk))
        time.sleep(AGENT_POLL_SECONDS)
    steps.release_if_clean(task, verdict)
    with transaction.atomic():
        operation = _lock(operation_id)
        if verdict.outcome == "succeeded":
            _record_result(operation, task, verdict.output)
        elif verdict.outcome == "needs_attention":
            _needs_attention(operation, f"agent task {task.pk}: {verdict.reason}")
        if task.type.startswith("core.service.") and steps.may_have_acted(task):
            record_service_state(task.agent.host_id, task.args, verdict.output or {})
    return {"outcome": verdict.outcome, "reason": verdict.reason}


@activity.defn(name="sweep_leases")
@_db
def sweep_leases() -> int:
    """The scheduled lease sweep (decision 0026): returns how many leases it expired."""
    expired = leases.expire_leases()
    runs.record(LEASE_SWEEP.id)  # DAT-4: the last good run
    return expired


ALL: list[Callable[..., Any]] = [
    load_authority,
    confirm_canceled,
    begin_execution,
    run_action,
    run_agent_task,
    finish,
    sweep_leases,
]
