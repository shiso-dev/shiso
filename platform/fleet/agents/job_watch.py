"""A job that runs on a server for hours: what SHISO asks about it, and which answers it believes.

A step of a plan that has `watch` starts such a job. Its task answers which run that is, and from
then on each question is a short task of its own (`<step>.ask-<n>`), so nothing waits for hours and
a restart of the agent, of SHISO or of the server loses nothing: the server's journal has the job's
words, and the next question reads on from the last answer. A question without a usable answer means
nothing; only the job's own end, for the run that was started, ends the step.

Who may start the job was decided when its start was issued. The questions change nothing, so they
go on under that authority also when the approval has run out or the person has lost the right.
"""

from collections.abc import Iterator
from typing import Any, NamedTuple

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.functions import Length
from django.utils import timezone

from fleet.agents import steps
from fleet.agents.job_answers import ASK, CANCEL, WORD, fits, readable
from fleet.agents.models import Agent, AgentTask, AgentTaskResult
from fleet.agents.steps import RESULT_GRACE, Verdict
from fleet.agents.tasks import OBSERVATION_TYPES, issue_task
from fleet.operations import leases, services
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation

S = AgentTask.State
ENDED = (S.SUCCEEDED, S.FAILED, S.REJECTED)
# the step ids of the tasks that are no steps of the plan
QUESTIONS = rf"\.(ask|cancel|{steps.REFUSED_START})-[0-9]+$"
OTHER_RUN = "Another run of this job is on, so nothing was started."


def judge_start(task: AgentTask, verdict: Verdict) -> Verdict:
    """What the agent's word about the start says about the job. When it may run and SHISO cannot
    follow it, a person has to look: the service stays with the operation."""
    output = verdict.output or {}
    if verdict.outcome == "failed" and output.get("may_run"):
        return _unsure(task, "job_may_run")
    if verdict.outcome != "succeeded":
        return verdict
    if output.get("result") == "already_running":  # by hand on the server: not ours to follow
        return Verdict("failed", OTHER_RUN, output)
    if output.get("result") != "started" or not readable(output):
        return _unsure(task, "start_not_readable")
    return verdict


def _unsure(task: AgentTask, reason: str) -> Verdict:
    steps.flag(task, reason)
    return Verdict("needs_attention", reason)


def _start(operation: Operation, step_id: str) -> tuple[AgentTask, dict[str, Any]]:
    task = AgentTask.objects.get(operation=operation, step_id=step_id)
    result = task.results.filter(state=S.SUCCEEDED).first()
    output = result.output if result else None
    if output is None or not readable(output):
        raise ValidationError("The job of this step was not started.")
    return task, output


def _tasks(operation: Operation, step_id: str, kind: str) -> models.QuerySet[AgentTask]:
    return AgentTask.objects.filter(operation=operation, step_id__startswith=f"{step_id}.{kind}-")


class Answer(NamedTuple):
    output: dict[str, Any]
    task: AgentTask


def _answers(operation: Operation, step_id: str, run: str, *only: models.Q) -> Iterator[Answer]:
    """The usable answers about this run, the newest first. Read one by one: there can be a hundred,
    and most callers want the first."""
    results = AgentTaskResult.objects.filter(
        task__in=_tasks(operation, step_id, ASK), state=S.SUCCEEDED, output__invocation_id=run
    )
    newest = results.filter(*only).select_related("task").order_by("-received_at", "-pk")
    for result in newest.iterator(chunk_size=1):
        output = result.output or {}
        if readable(output) and output["invocation_id"] == run and fits(WORD, output.get("state")):
            yield Answer(output, result.task)


class End(NamedTuple):
    verdict: Verdict
    task: AgentTask


def end_of(operation: Operation, step_id: str) -> End | None:
    """The end of the step's job, if SHISO has heard it; always the same one."""
    _, start = _start(operation, step_id)
    ended = ~models.Q(output__state="running")
    ends = list(_answers(operation, step_id, start["invocation_id"], ended))
    if not ends:
        return None
    output, task = ends[-1]
    error = output.get("error") if fits(WORD, output.get("error")) else ""
    if output["state"] == "done":
        return End(Verdict("succeeded", output=output), task)
    if error == "cancelled" and operation.state == Operation.State.CANCELING:
        return End(Verdict("canceled", output=output), task)
    word = output["state"].replace("_", " ")
    reason = f"The job ended: {word}" + (f" ({error})" if error else "")
    return End(Verdict("failed", reason, output), task)


def is_open(task: AgentTask) -> bool:
    """The agent may still answer it."""
    task = AgentTask.objects.get(pk=task.pk)
    return task.state not in ENDED and timezone.now() < task.expires_at + RESULT_GRACE


@transaction.atomic
def ask(operation_id: str, step_id: str) -> AgentTask | None:
    """The question that is open, or a new one; None when the end is known or no agent can be asked.
    The operation's row is locked, so two workers ask one question. An operation that somebody wants
    to stop also asks the job to stop, until the agent has left that request."""
    operation = Operation.objects.select_for_update().get(pk=operation_id)
    if operation.state in services.TERMINAL:
        raise ValidationError(f"The operation is {operation.state}.")
    watch = steps.watch_of(operation, step_id)
    if watch is None or watch["task_type"] not in OBSERVATION_TYPES:
        raise ValidationError("This step has nothing to watch.")
    if end_of(operation, step_id) is not None:
        return None
    start, output = _start(operation, step_id)
    run = {"unit": start.args["unit"], "invocation_id": output["invocation_id"]}
    if operation.state == Operation.State.CANCELING:
        _leave_cancel(operation, start, run)
    last = _last(operation, step_id, ASK)
    if last is not None and is_open(last):
        return last
    heard = next(_answers(operation, step_id, run["invocation_id"]), None)
    cursor = heard.output["cursor"] if heard else output["cursor"]
    return _issue(start, ASK, watch["task_type"], {**run, "cursor": cursor}, 0)


def _last(operation: Operation, step_id: str, kind: str) -> AgentTask | None:
    numbered = _tasks(operation, step_id, kind)
    return numbered.order_by(Length("step_id").desc(), "-step_id").first()  # 10 after 9


def _leave_cancel(operation: Operation, start: AgentTask, run: dict[str, str]) -> None:
    action = ACTIONS.get(operation.action_type)
    last = _last(operation, start.step_id, CANCEL)
    if action is None or not action.cancel_task:
        return
    if last is not None and (last.state == S.SUCCEEDED or is_open(last)):
        return
    if leases.check_fence(start.resource, start.fencing_generation):  # only while it is ours
        _issue(start, CANCEL, action.cancel_task, run, start.fencing_generation)


def _issue(
    start: AgentTask, kind: str, task_type: str, args: dict[str, Any], generation: int
) -> AgentTask | None:
    agent = Agent.objects.filter(host_id=start.agent.host_id, revoked_at__isnull=True).first()
    if agent is None:
        return None
    operation = start.operation
    number = _tasks(operation, start.step_id, kind).count() + 1
    try:
        return issue_task(
            agent=agent, operation=operation, step_id=f"{start.step_id}.{kind}-{number}",
            type=task_type, type_version=1, args=args, resource=start.resource,
            fencing_generation=generation, authority_ref=start.authority_ref, ttl=steps.task_ttl(),
        )  # fmt: skip
    except ValidationError:  # an agent that is too old for it is one that cannot be asked
        return None


def progress(operation: Operation) -> dict[str, dict[str, Any]]:
    """For a person: the last usable answer about each watched step, its words and numbers only."""
    found: dict[str, dict[str, Any]] = {}
    for effect in steps.planned(operation):
        step_id = effect["step_id"]
        if "watch" not in effect:
            continue
        try:
            _, start = _start(operation, step_id)
        except (AgentTask.DoesNotExist, ValidationError):
            continue
        if heard := next(_answers(operation, step_id, start["invocation_id"]), None):
            found[step_id] = {
                key: value
                for key, value in heard.output.items()
                if key not in ("invocation_id", "cursor")
                and fits(WORD, key)
                and (fits(WORD, value) or type(value) is int)
            }
    return found
