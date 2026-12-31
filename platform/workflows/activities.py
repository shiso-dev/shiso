"""Activities for OperationWorkflow. Django ORM is allowed here, not in the workflow module.

They are synchronous and run in the worker's thread pool, so every call closes stale database
connections around itself. Permission/validation failures become non-retryable errors; database
outages stay retryable. Each activity is safe to repeat: begin_execution and finish check the state
first, and run_action writes `Operation.result` only while it is empty.
"""

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from django.core.exceptions import ValidationError
from django.db import close_old_connections, transaction
from django.db.models import QuerySet
from django.utils import timezone
from temporalio import activity
from temporalio.exceptions import ApplicationError

from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_error_text
from base.configuration import values
from base.runner import runs
from base.runner.errors import _db as _db
from base.runner.errors import _non_retryable as _non_retryable
from discovery.ingest import record_service_state
from fleet.agents import job_watch, steps
from fleet.agents.models import AgentTask
from fleet.agents.tasks import OBSERVATION_TYPES
from fleet.operations import approvals, leases, services
from fleet.operations.actions import ACTIONS, agent_step, needs_approval, reads_check
from fleet.operations.leases import LeaseConflict
from fleet.operations.models import Approval, Operation
from fleet.schedules import LEASE_SWEEP
from workflows.operation import MAX_ID, MAX_REASON

S = Operation.State
AGENT_POLL_SECONDS = 1.0
ANSWER_SECONDS = 20.0  # an agent that is there answers a question about its job sooner
UNDER_WAY = (S.RUNNING, S.CANCELING)
SERVICES_CHANGED = "The services of this environment changed since the plan. Ask again."
SERVER_CHANGED = "The server changed since the plan. Check again."
# kept in place of an answer that the action would have to judge, and its module is gone
UNREAD = {"reason": "The module of this action is not loaded, so nobody can read the answer."}


def _lock(operation_id: str) -> Operation:  # call inside transaction.atomic
    return Operation.objects.select_for_update().get(pk=operation_id)


def _judge(operation: Operation, approval_id: int) -> str:
    """'' when this approval lets the operation run now, else the reason it does not. An operation
    that needs no approval (non-production service control, 0170) is sent id 0 at creation."""
    values.forget()  # the platform writes settings in another process: judge by them as they are
    effects = services.latest_effects(operation)
    if approval_id == 0 and not needs_approval(operation.action_type, operation.targets, effects):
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
    if approvals.is_own_request(approval.approver_id, operation):
        return approvals.OWN_REQUEST
    if not approvals.approval_counts(approval):
        return "approver_not_authorised"  # also a stale plan revision, which always invalidates
    if operation.state != S.QUEUED:
        return f"state_{operation.state}"
    return ""


def _rejected(operation: Operation, reason: str, approval_id: int, event_id: int) -> str:
    """Call with the operation locked. One that was to run without an approval and needs one by now,
    or had only its requester's while somebody else must approve, waits for it like any other, so
    the approvers find it in their list."""
    own = reason == approvals.OWN_REQUEST
    # what runs or ended keeps its history; only its next step is refused
    if own and operation.state in (S.QUEUED, S.WAITING_FOR_APPROVAL):
        approvals.drop_own_approvals(system_actor(), operation)
    if (
        (approval_id == 0 or own)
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
        if operation.state in UNDER_WAY:
            return ""  # an earlier attempt committed before its acknowledgment was lost
        reason = _judge(operation, approval_id)
        if reason:
            return _rejected(operation, reason, approval_id, event_id)
        approvals.drop_own_approvals_at_start(system_actor(), operation, approval_id)
        services.transition(operation, S.RUNNING)
    return ""


def _runs_plan(operation: Operation) -> bool:
    action = ACTIONS.get(operation.action_type)  # None: its module is not loaded any more
    return action is not None and action.runs_plan


def _reads_check(operation: Operation) -> bool:
    return operation.action_type in ACTIONS and reads_check(services.latest_effects(operation))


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
        raise _non_retryable(
            SERVER_CHANGED if reads_check(content["effects"]) else SERVICES_CHANGED
        )
    return now


def _set_turn_asked(operation: Operation, at: datetime | None) -> None:
    """A wait that begins or ends is a change of status: saved, so the status follows."""
    operation.turn_asked_at = at
    operation.save(update_fields=["turn_asked_at", "updated_at"])


def _note_wait(operation: Operation) -> None:
    """Note that it asked, which keeps its place among those that wait. Its clock stands still."""
    if operation.turn_asked_at:  # asked again: nothing that its followers read changed
        Operation.objects.filter(pk=operation.pk).update(turn_asked_at=timezone.now())
    else:
        _set_turn_asked(operation, timezone.now())
    services.job_waits(operation)


def _refused(exc: LeaseConflict) -> ApplicationError:
    """What a person reads when something is taken: it says what, and never names a turn."""
    named = [r for r in exc.resources if not r.startswith(leases.TURN)]
    words = str(LeaseConflict(named)) if named else "Another job runs on the server."
    return ApplicationError(words)


def _service_steps(operation: Operation) -> list[dict[str, Any]] | None:
    """The planned steps, if the plan still holds, with every resource leased: a conflict stops the
    operation before the first service is touched. Safe to repeat, it finds its own leases. One that
    was cancelled in between needs none: its next step does not start. None while only the job of
    another operation has its turn on the server, or one that was approved before this one waits for
    it: then this one holds nothing, not even its service.
    """
    canceling = operation.state == S.CANCELING  # and what changed meanwhile does not matter
    now = steps.planned(operation) if canceling else _plan_that_holds(operation)
    for step in now:
        if "watch" in step and (asks := step["watch"]["task_type"]) not in OBSERVATION_TYPES:
            raise _non_retryable(f"{asks} changes something, so no job can be watched with it.")
    ttl = steps.lease_ttl(len(now)) + steps.watching_ttl(now)
    try:
        if operation.state == S.RUNNING:
            if steps.turns_ahead(operation):
                _note_wait(operation)
                return None
            wanted = {step["resource"] for step in now} | steps.turns(operation)
            leases.acquire(operation, wanted, ttl)
            services.job_runs(operation)
    except LeaseConflict as exc:  # another operation holds one, or it awaits reconciliation: retry
        if all(resource.startswith(leases.TURN) for resource in exc.resources):
            _note_wait(operation)
            return None
        raise _refused(exc) from exc
    if operation.turn_asked_at:
        _set_turn_asked(operation, None)
    return [{k: v for k, v in step.items() if k != "effect"} for step in now]


def _step_ids(operation: Operation) -> set[str]:
    return {e["step_id"] for e in steps.planned(operation)}


def _record_result(
    operation: Operation, step_id: str, task: AgentTask, output: dict[str, Any] | None
) -> str:
    """Once per step: the operation's result, or its entry when the operation has several steps.
    `task` is the one that brought it: the step's own, or the question that heard its job's end.
    Returns why the step failed after all: the "reason" of what the action's `keep_result` kept.
    Without the action nobody can judge what a reading step says, so nothing of it is kept."""
    planned = _step_ids(operation)
    several = len(planned) > 1
    done = (operation.result or {}).get("steps", {}) if several else {}
    entry = done.get(step_id) if several else operation.result
    action = ACTIONS.get(operation.action_type)
    keep = action.keep_result if action else None
    reads = task.type in OBSERVATION_TYPES and steps.watch_of(operation, step_id) is None
    unread = action is None and reads
    if entry is None:
        kept = keep(task, output or {}) if keep else output
        if unread:
            kept = UNREAD
        entry = {"task_id": str(task.pk), "type": task.type, "output": kept}
        if planned:  # else `result` is the action's own record of its work, as of a scan
            operation.result = {"steps": {**done, step_id: entry}} if several else entry
            operation.save(update_fields=["result", "updated_at"])
    # also at a later attempt, when an earlier one could still read the answer
    return UNREAD["reason"] if unread or entry["output"] == UNREAD else _reason(entry, keep)


def _reason(entry: dict[str, Any], keep: object) -> str:
    return str(entry["output"].get("reason", "")) if keep else ""


@activity.defn(name="run_action")
@_db
def run_action(operation_id: str) -> dict[str, Any] | None:
    """Do the action's effect in the worker (`noop.echo`), or, for an agent action, return the
    step the workflow must hand to `run_agent_task`, or {"steps": [...]} when there are several.
    {"wait": True}: it is not its turn yet, so the workflow asks again later.
    The result is recorded in the workflow's history, so what the workflow does with it replays the
    same way."""
    with transaction.atomic():
        operation = _lock(operation_id)
        if operation.state not in UNDER_WAY:
            raise _non_retryable(f"operation is {operation.state}, not running")
        if operation.action_type == "agent.noop_marker":
            content = services.latest_revision(operation).content
            return agent_step(content["targets"], content["arguments"])
        if _runs_plan(operation):
            planned = _service_steps(operation)
            if planned is None:
                return {"wait": True}
            return planned[0] if len(planned) == 1 else {"steps": planned}
        if operation.result is not None:
            return None  # a retry: the effect already happened and is recorded
        if _reads_check(operation):  # a newer look at the server may say something else
            _plan_that_holds(operation)
        if operation.action_type != "noop.echo":
            raise _non_retryable("unsupported action type")
        message = services.latest_revision(operation).content["arguments"]["message"]
        operation.result = {"echo": message}
        operation.save(update_fields=["result", "updated_at"])
        return None


def _needs_attention(operation: Operation, reason: str, **detail: Any) -> None:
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
        detail={
            "reason": scrub_error_text(reason)[:MAX_REASON],
            **detail,
            **steps.service_results(operation),
        },
    )


def _refuse_step(operation: Operation, differs: list[str]) -> None:
    """A step that is none of the plan's stops an operation under way. On one that stopped already
    it is still written down, once, so nothing grows. Call inside the transaction that locked it."""
    detail = {"differs": ", ".join(differs)}
    if operation.state in UNDER_WAY:
        _needs_attention(operation, steps.NOT_THE_PLANNED_STEP, **detail)
        return
    told = AuditEvent.objects.filter(target_id=str(operation.pk), detail__has_key="differs")
    if not told.exists():
        audit.record(
            system_actor(),
            "operation.step_refused",
            operation,
            client=services.audit_client(operation),
            outcome=AuditEvent.Outcome.DENIED,
            detail=detail,
        )


def _step_succeeded(
    operation: Operation, step: dict[str, Any], entry: dict[str, Any] | None
) -> bool:
    """The database's verdict on a planned step whose answer `entry` keeps."""
    if entry is None:
        return False
    if "watch" in step:
        end = job_watch.end_of(operation, step["step_id"])
        return end is not None and end.verdict.outcome == "succeeded"
    action = ACTIONS.get(operation.action_type)
    if entry["output"] == UNREAD or _reason(entry, action and action.keep_result):
        return False
    return AgentTask.objects.filter(
        operation=operation,
        step_id=step["step_id"],
        state=AgentTask.State.SUCCEEDED,
        needs_attention=False,
    ).exists()


def _has_succeeded(operation: Operation) -> bool:
    """Whether every step of the plan has its verdict of success, and what its action asks for
    besides (`Action.complete`). An action whose plan has no step does its work in the platform, and
    `result` is what it recorded there."""
    result = operation.result
    if result is None:
        return False
    action = ACTIONS.get(operation.action_type)
    if action and action.complete and not action.complete(operation):
        return False
    planned = steps.planned(operation)
    done = result.get("steps", {}) if len(planned) > 1 else {e["step_id"]: result for e in planned}
    return all(_step_succeeded(operation, e, done.get(e["step_id"])) for e in planned)


def _succeed(operation: Operation) -> None:
    """Only what the database says was done; call inside the transaction that locked it."""
    if not _has_succeeded(operation):
        raise _non_retryable("no stored result; not reporting success")
    if operation.state in UNDER_WAY:
        operation = services.transition(operation, S.VERIFYING)
    services.transition(operation, S.SUCCEEDED)
    if _runs_plan(operation):  # others change nothing on a server
        audit.record(
            system_actor(),
            "operation.succeeded",
            operation,
            client=services.audit_client(operation),
            detail={
                "action_type": operation.action_type,
                **steps.service_results(operation),
            },
        )


def _offered_changes(operation: Operation) -> QuerySet[AgentTask]:
    """The tasks of its steps that change something and were offered to the agent."""
    offered = AgentTask.objects.filter(operation=operation, last_offered_at__isnull=False).exclude(
        type__in=OBSERVATION_TYPES  # reading changes nothing
    )
    if planned := _step_ids(operation):  # the questions about a job are no steps
        offered = offered.filter(step_id__in=planned)
    return offered


def _may_have_acted(operation: Operation) -> bool:
    """A step was offered to the agent, and SHISO knows no end of it."""
    return _offered_changes(operation).exclude(step_id__in=steps.ended(operation)).exists()


def _end_unknown(operation: Operation) -> bool:
    """A planned step was offered and has no certain last word, or a job of it may still run. Judged
    here too: the agent's answer can be in before `run_agent_task` has read it."""
    for task in _offered_changes(operation).filter(step_id__in=_step_ids(operation)):
        verdict = steps.verdict(task)
        if steps.watch_of(operation, task.step_id) is not None:
            verdict = job_watch.judge_start(task, verdict)
        if not verdict.settled or verdict.outcome == "needs_attention":
            return True
    return bool(steps.running_jobs(operation))


@activity.defn(name="finish")
@_db
def finish(operation_id: str, outcome: str, reason: str) -> str:
    """Close the operation, as far as the database agrees. One that needs attention is left to a
    person, and to claim its success is an error. "succeeded" needs the verdict of every step.
    "failed" and "canceled" of one whose end is not certain make it need attention, and it keeps
    what it holds. `unsure` is for an agent step that broke after its task was offered: the effect
    may have happened; if the task was never offered it is a plain failure. Returns the state it
    chose: needs_attention or failed."""
    with transaction.atomic():
        operation = _lock(operation_id)
        if operation.state in services.TERMINAL:
            return ""
        if operation.state == S.NEEDS_ATTENTION:
            if outcome == "succeeded":
                raise _non_retryable("the operation needs attention; not reporting success")
            return "needs_attention"
        steps.withdraw(operation)  # also a request to stop a job that was done before it was read
        if outcome == "unsure":
            if _may_have_acted(operation):
                _needs_attention(operation, reason)
                return "needs_attention"
            outcome = "failed"
        if outcome != "succeeded" and operation.state in UNDER_WAY and _end_unknown(operation):
            _needs_attention(operation, reason)
            return "needs_attention"
        leases.settle(operation)  # every end from here on is a known one
        if outcome == "canceled":  # the person and the reason are in the request's own event
            services.transition(operation, S.CANCELED)
            audit.record(
                system_actor(),
                "operation.canceled",
                operation,
                client=services.audit_client(operation),
            )
            return ""
        if outcome == "succeeded":
            _succeed(operation)
            return ""
        services.transition(operation, S.FAILED)
        audit.record(
            system_actor(),
            "operation.failed",
            operation,
            client=services.audit_client(operation),
            outcome=AuditEvent.Outcome.FAILED,
            detail={
                "reason": scrub_error_text(reason)[:MAX_REASON],
                **steps.service_results(operation),
            },
        )
        return "failed"


def _is_called_off(operation: Operation, step_id: str) -> bool:
    """Before a step gets its task: cancelled meanwhile, or the plan changed (raises)."""
    if AgentTask.objects.filter(operation=operation, step_id=step_id).exists():
        return False
    if operation.state == S.CANCELING:
        return True
    if _runs_plan(operation) or _reads_check(operation):  # a scan may have come in between
        _plan_that_holds(operation)
    return False


def _called_back(task: AgentTask) -> bool:
    """The operation was cancelled before the agent fetched this task, which it then never gets."""
    if task.last_offered_at is not None:
        return False
    with transaction.atomic():
        operation = _lock(str(task.operation_id))
        if operation.state == S.CANCELING:
            steps.withdraw(operation)
        task.refresh_from_db()  # fetched in the same moment: then its answer counts
        return operation.state == S.CANCELING and task.last_offered_at is None


def _settled(task: AgentTask) -> steps.Verdict:
    while True:
        close_old_connections()
        if _called_back(task):
            return steps.Verdict("canceled")
        verdict = steps.verdict(task)
        if verdict.settled:
            return verdict
        if activity.is_cancelled() or activity.is_worker_shutdown():
            raise ApplicationError("the worker is stopping; the next attempt resumes this task")
        activity.heartbeat(str(task.pk))
        time.sleep(AGENT_POLL_SECONDS)


def _answered(operation: Operation, **step: Any) -> tuple[AgentTask, steps.Verdict]:
    """The step's task and its end. An older agent that does not know a job's memory gets the start
    once more, without it."""
    while True:
        try:
            task = steps.ensure_task(operation, **step)
        except LeaseConflict as exc:  # held by another one, or awaits reconciliation: retry
            raise _refused(exc) from exc
        verdict = _settled(task)
        if not steps.refused_memory(task):
            return task, verdict


def _judged(
    operation: Operation, step_id: str, task: AgentTask, verdict: steps.Verdict
) -> steps.Verdict:
    """A step that succeeded on the server, after the action has read its answer."""
    if refused := _record_result(operation, step_id, task, verdict.output):
        # a step that changes something has not "failed" because its answer is not liked
        action = ACTIONS.get(operation.action_type)
        final = action is not None and refused in action.final_reasons
        outcome = "failed" if final or task.type in OBSERVATION_TYPES else "needs_attention"
        return steps.Verdict(outcome, refused)
    if operation.state == S.NEEDS_ATTENTION:  # an earlier attempt said so: the lease stays
        return steps.Verdict("needs_attention", "The operation needs attention already.")
    return verdict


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
    Returns {"outcome": succeeded | failed | needs_attention | canceled, "reason"}; canceled when
    somebody cancelled the operation before this step was issued. A result that is stale or
    whose outcome is unknown becomes
    needs_attention, never success; only a succeeded, current result stores `Operation.result` (one
    entry per step when the plan has several). A service then shows the state the agent read last,
    also after a failure. A step that starts a job (`watch`) only begins here: `watch_job` hears its
    end, and until then the lease stays.
    """
    operation = Operation.objects.get(pk=operation_id)
    if operation.state not in (*UNDER_WAY, S.NEEDS_ATTENTION):
        raise _non_retryable(f"operation is {operation.state}, not running")
    if _is_called_off(operation, step_id):
        return {"outcome": "canceled", "reason": ""}
    try:
        task, verdict = _answered(
            operation, step_id=step_id, host_id=host_id, task_type=task_type, args=args,
            resource=resource,
        )  # fmt: skip
    except steps.StepRefused as refused:
        with transaction.atomic():
            _refuse_step(_lock(operation_id), refused.differs)
        return {"outcome": "needs_attention", "reason": steps.NOT_THE_PLANNED_STEP}
    watched = steps.watch_of(operation, step_id) is not None
    if watched:
        verdict = job_watch.judge_start(task, verdict)
    with transaction.atomic():
        operation = _lock(operation_id)
        if verdict.outcome == "succeeded" and not watched:
            verdict = _judged(operation, step_id, task, verdict)
        if verdict.outcome == "needs_attention":
            _needs_attention(operation, f"agent task {task.pk}: {verdict.reason}")
        if task.type.startswith("core.service.") and steps.may_have_acted(task):
            record_service_state(task.agent.host_id, task.args, verdict.output or {})
    if not watched and not steps.has_jobs(operation):  # with one, `finish` gives all back together
        steps.release_if_clean(task, verdict)
    return {"outcome": verdict.outcome, "reason": scrub_error_text(verdict.reason)}


@activity.defn(name="watch_job")
@_db
def watch_job(operation_id: str, step_id: str, last: bool) -> dict[str, str]:
    """Ask once how the job of a step is doing (`fleet.agents.job_watch`), and wait a moment for the
    answer. Returns {"outcome", "reason"}: running, succeeded, failed, canceled or needs_attention;
    running also when nobody answered. `last`: the job's longest time is over, so when its end is
    not known now a person has to look. The end is recorded once, a failed one too."""
    until = time.monotonic() + ANSWER_SECONDS
    question = job_watch.ask(operation_id, step_id)
    while question is not None and time.monotonic() < until and job_watch.is_open(question):
        if activity.is_cancelled() or activity.is_worker_shutdown():
            raise ApplicationError("the worker is stopping; the next attempt finds this question")
        activity.heartbeat(str(question.pk))
        time.sleep(AGENT_POLL_SECONDS)
        close_old_connections()
    with transaction.atomic():
        operation = _lock(operation_id)
        end = job_watch.end_of(operation, step_id)
        if end is not None:
            _record_result(operation, step_id, end.task, end.verdict.output)
            return {"outcome": end.verdict.outcome, "reason": scrub_error_text(end.verdict.reason)}
        if last:
            _needs_attention(operation, "the end of the job was not heard in its longest time")
            return {"outcome": "needs_attention", "reason": "no_end"}
    return {"outcome": "running", "reason": ""}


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
    watch_job,
    finish,
    sweep_leases,
]
