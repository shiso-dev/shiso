"""One workflow step run by an agent: lease, task, verdict.

The workflow activity `run_agent_task` (workflows/activities.py) calls these; they keep the
decisions in the agents layer and read the database only, never Temporal (decision 0019).

A step issues at most one task (`agenttask_one_per_step`), under the lease the operation holds on
the task's resource (a mutation; an observation takes no lease), so a retried activity finds its
task instead of making another. The verdict reads `AgentTask.status`, never `state`, so a stale
fence or an interrupted mutation can never present as success (agent-v1.md section 11).
"""

from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from base.configuration.values import settings_value
from base.runner.names import LONGEST_TURN_GAP
from fleet.agents.models import Agent, AgentTask, Host
from fleet.agents.tasks import OBSERVATION_TYPES, issue_task
from fleet.operations import approvals, leases, services
from fleet.operations.actions import ACTIONS, needs_approval
from fleet.operations.models import (
    Approval,
    Operation,
    PlanRevision,
    ResourceFence,
    ResourceLease,
)

# The lease must outlive the task and its reporting (section 11): an expired lease reads as stale.
LEASE_GRACE = timedelta(minutes=5)
# After `expires_at` the agent cannot start the task any more; this much longer is allowed for a
# late report before the platform stops waiting.
RESULT_GRACE = timedelta(seconds=30)
NOT_THE_PLANNED_STEP = (
    "SHISO did not send a step to the server, because it does not match this operation's plan."
)


class StepRefused(ValidationError):
    """A task was asked for that is no step of the operation. `differs` names what does not match
    ("step" when there is no such step), never the values: arguments may hold paths."""

    def __init__(self, differs: list[str]) -> None:
        super().__init__(NOT_THE_PLANNED_STEP)
        self.differs = differs


def task_ttl() -> timedelta:
    return timedelta(seconds=int(settings_value("fleet.task_ttl_seconds")))


def planned(operation: Operation) -> list[dict[str, Any]]:
    """The agent's steps in the operation's plan."""
    return _agent_effects(operation.plan_revisions.order_by("-number").first())


def _agent_effects(revision: PlanRevision | None) -> list[dict[str, Any]]:
    effects = revision.content.get("effects", []) if revision else []
    return [e for e in effects if e["effect"] == "agent_task"]


def _checked_step(
    operation: Operation, step_id: str, task: AgentTask | None, given: dict[str, Any]
) -> dict[str, Any]:
    """The step as the database has it; `StepRefused` when there is none or `given` differs from
    it. For a task that is there, the approved plan counts, also when there is a newer one that
    nobody approved. Else the newest, which is the only one an approval can hold for."""
    action = ACTIONS.get(operation.action_type)
    if action is not None and action.steps is not None:
        found = action.steps(operation)
    else:
        approval = operation.approvals.order_by("-approved_at", "-pk").first() if task else None
        found = _agent_effects(approval.plan_revision) if approval else planned(operation)
    step = next((e for e in found if e["step_id"] == step_id), None)
    if step is None:
        raise StepRefused(["step"])
    if differs := [name for name, value in given.items() if step[name] != value]:
        raise StepRefused(differs)
    return step


def watch_of(operation: Operation, step_id: str) -> dict[str, Any] | None:
    """How the job that this step starts is watched (`job_watch`); None for a step that is over when
    its task is. {"task_type": what asks for its state, "longest_seconds": when SHISO stops waiting,
    "gap_seconds": the largest pause between two questions}. shortcut: each question is a few
    entries in the workflow's history, so keep longest / gap under about 4,000."""
    return next((e.get("watch") for e in planned(operation) if e["step_id"] == step_id), None)


def has_jobs(operation: Operation) -> bool:
    return any("watch" in effect for effect in planned(operation))


def turns(operation: Operation) -> set[str]:
    """What the operation takes beside its services: a turn on each server where it starts a job
    that shares the memory with others (`Action.job_memory`)."""
    action = ACTIONS.get(operation.action_type)
    if action is None or action.job_memory is None:
        return set()
    return {f"{leases.TURN}{e['host_id']}" for e in planned(operation) if "watch" in e}


def _blocked(operation: Operation, own: AbstractSet[str] = frozenset()) -> bool:
    """Whether a free turn would not help: it holds something already, or what its steps work on is
    taken or waits for a person. `own`: the turns among those, which it waits for."""
    wanted = [e["resource"] for e in planned(operation) if e["resource"] not in own]
    held = ResourceLease.objects.filter(released_at=None)
    return (
        held.filter(operation=operation).exists()
        or held.filter(resource__in=wanted).exists()
        or ResourceFence.objects.filter(resource__in=wanted, needs_reconciliation=True).exists()
    )


def turns_ahead(operation: Operation) -> set[str]:
    """The turns it leaves to the oldest of those that were approved to run before it, wait for the
    same one and are not held up by their services. One that has ended, or that nobody asks for any
    more, stops nobody. One that works on two servers is waited for while its other turn is taken,
    so this server is idle meanwhile: letting others pass would starve it."""
    names = turns(operation)
    if not names or _blocked(operation):
        return set()
    approved = Approval.objects.filter(operation=OuterRef("pk"), invalidated_at=None)
    queue = Operation.objects.annotate(  # without an approval, the request itself is the authority
        since=Coalesce(Subquery(approved.values("approved_at")[:1]), "created_at")
    )
    own = queue.get(pk=operation.pk)
    on_the_same = Q()  # asked of the database: those of other servers cost nothing here
    for effect in planned(operation):
        if "watch" in effect:
            on_the_same |= Q(content__contains={"effects": [{"host_id": effect["host_id"]}]})
    waiting = queue.filter(
        Q(since__lt=own.since) | Q(since=own.since, pk__lt=own.pk),
        Exists(PlanRevision.objects.filter(on_the_same, operation=OuterRef("pk"))),
        state=Operation.State.RUNNING,
        turn_asked_at__gte=timezone.now() - timedelta(seconds=3 * LONGEST_TURN_GAP),
    )
    for other in waiting.order_by("since", "pk"):
        if (shared := names & turns(other)) and not _blocked(other):
            return shared
    return set()


def waits_for_turn(operation: Operation) -> dict[str, Any] | None:
    """For a person: the step that waits until another operation's job on its server is over. Until
    the operation has all it needs it has nothing. While somebody holds its service it does not wait
    but fails soon."""
    if operation.state != Operation.State.RUNNING:
        return None
    effects = planned(operation)
    # A turn can be a step's own resource, as a send's is.
    own = {e["resource"] for e in effects if e["resource"].startswith(leases.TURN)}
    if not (names := turns(operation) | own):
        return None
    if AgentTask.objects.filter(operation=operation).exists() or _blocked(operation, own):
        return None
    held = ResourceLease.objects.filter(released_at=None, resource__in=names)
    busy = set(held.values_list("resource", flat=True)) | turns_ahead(operation)
    waiting = [e for e in effects if f"{leases.TURN}{e['host_id']}" in busy]
    return (waiting or effects)[0]


def ended(operation: Operation) -> set[str]:
    """The ids of the steps whose end is recorded."""
    result = operation.result or {}
    ids = [e["step_id"] for e in planned(operation)]
    return set(result.get("steps", {})) if len(ids) > 1 else set(ids if result else [])


def running_jobs(operation: Operation) -> set[str]:
    """The resources beside which a job of this operation may still run: its start reached the agent
    and did not fail, and SHISO never heard the end. Nobody may take them for free. A start that
    found another run on started none of this operation, unless its word came too late to count."""
    open_steps = {e["step_id"] for e in planned(operation) if "watch" in e} - ended(operation)
    starts = AgentTask.objects.filter(
        operation=operation, step_id__in=open_steps, last_offered_at__isnull=False
    ).exclude(state__in=(AgentTask.State.FAILED, AgentTask.State.REJECTED), needs_attention=False)
    starts = starts.exclude(needs_attention=False, results__output__result="already_running")
    return set(starts.values_list("resource", flat=True))


REFUSED_START = "refused"  # `<step>.refused-1`: the start that an older agent did not know


def _with_memory(operation: Operation, step_id: str, args: dict[str, Any]) -> dict[str, Any]:
    """The start of a job says how much memory it may use, as that is now. An agent that refused it
    gets the start without it."""
    action = ACTIONS.get(operation.action_type)
    if action is None or action.job_memory is None or watch_of(operation, step_id) is None:
        return args
    if has_refused_memory(operation, step_id):
        return args
    return {**args, "memory_mb": action.job_memory(operation)}


def _with_start_args(operation: Operation, step_id: str, args: dict[str, Any]) -> dict[str, Any]:
    action = ACTIONS.get(operation.action_type)
    if action is None or action.start_args is None or watch_of(operation, step_id) is None:
        return args
    return {**args, **action.start_args(operation)}


def has_refused_memory(operation: Operation, step_id: str) -> bool:
    aside = f"{step_id}.{REFUSED_START}-1"
    return AgentTask.objects.filter(operation=operation, step_id=aside).exists()


def refused_memory(task: AgentTask) -> bool:
    """An agent from before `memory_mb` refuses a start that has it, and has changed nothing: put
    that task aside, so that `ensure_task` makes the same start once more without it."""
    if "memory_mb" not in task.args:
        return False
    refused = task.results.filter(state=AgentTask.State.REJECTED, error_code="args_invalid")
    if not refused.exists():
        return False
    AgentTask.objects.filter(pk=task.pk).update(step_id=f"{task.step_id}.{REFUSED_START}-1")
    return True


def ensure_task(
    operation: Operation,
    *,
    step_id: str,
    host_id: int,
    task_type: str,
    args: dict[str, Any],
    resource: str,
) -> AgentTask:
    """The step's task, created on the first call: lease the resource, bind to the host's active
    agent, issue the task with the lease generation. Repeating the call returns the same task.
    What the caller says of the step must be what the operation's plan says, else `StepRefused`; the
    task is made from the plan's values. Raises `leases.LeaseConflict` while another operation holds
    the resource, ValidationError when the host has no active agent or the operation has no approval
    that still holds, and PermissionDenied when no approval is needed and the requester has lost
    the right."""
    existing = AgentTask.objects.filter(operation=operation, step_id=step_id).first()
    given = {"task_type": task_type, "args": args, "resource": resource, "host_id": host_id}
    step = _checked_step(operation, step_id, existing, given)
    if existing is not None:
        return existing
    task_type, args, resource, host_id = (step[name] for name in given)
    host = Host.objects.get(pk=host_id)
    agent = Agent.objects.filter(host=host, revoked_at__isnull=True).first()
    if agent is None:
        raise ValidationError("The host has no active agent.")
    approval = approvals.current_valid_approval(operation)
    if approval is not None:
        authority_ref = f"approval:{approval.pk}"
    elif not needs_approval(
        operation.action_type, operation.targets, effects := services.latest_effects(operation)
    ):
        if ACTIONS[operation.action_type].capability:
            arguments = services.latest_revision(operation).content["arguments"]
            services.require_capability(
                operation.principal,
                operation.action_type,
                operation.targets,
                arguments,
                effects,
            )
        authority_ref = f"operation:{operation.pk}"  # the request itself is the authority
    else:
        raise ValidationError("The operation has no live approval.")
    ttl = task_ttl()
    try:
        with transaction.atomic():
            # `finish` holds the same lock: no task appears after the operation ended
            state = Operation.objects.select_for_update().get(pk=operation.pk).state
            # one that needs attention waits for a person: no new step runs beside what they look at
            if state in services.TERMINAL or state == Operation.State.NEEDS_ATTENTION:
                raise ValidationError(f"The operation is {state}.")
            # An observation changes nothing, so it takes no lease and is not fenced (generation 0):
            # a lost scan then cannot block its host (agent-v1.md section 11).
            generation = 0
            if task_type not in OBSERVATION_TYPES:
                # one that holds the leases of all its steps already gets the same generation back
                # and keeps them for the whole of this step, however late it starts
                # a job's turn too: it lasts as long, and one somebody else has by now is a conflict
                ttl_of_step = lease_ttl(1) + watching_ttl([step])
                watched = "watch" in step
                wanted = {resource} | (turns(operation) if watched else set())
                generation = leases.acquire(operation, wanted, ttl_of_step)[resource]
            return issue_task(
                agent=agent, operation=operation, step_id=step_id, type=task_type, type_version=1,
                args=_with_start_args(operation, step_id, _with_memory(operation, step_id, args)),
                resource=resource,
                fencing_generation=generation, authority_ref=authority_ref, ttl=ttl,
            )  # fmt: skip
    except IntegrityError:  # two attempts raced; the constraint kept the first
        return AgentTask.objects.get(operation=operation, step_id=step_id)


@dataclass(frozen=True)
class Verdict:
    outcome: str  # "waiting" | "succeeded" | "failed" | "needs_attention"
    reason: str = ""
    output: dict[str, Any] | None = None  # of a failure: what the agent still knew

    @property
    def settled(self) -> bool:
        return self.outcome != "waiting"


def flag(task: AgentTask, reason: str) -> None:
    """Mark the task needs-attention (idempotent) and audit it."""
    with transaction.atomic():
        locked = AgentTask.objects.select_for_update().get(pk=task.pk)
        if locked.needs_attention:
            return
        locked.needs_attention, locked.attention_reason = True, reason
        locked.save(update_fields=["needs_attention", "attention_reason"])
        audit.record(
            system_actor(),
            "agent_task.needs_attention",
            locked,
            detail={"agent_id": str(locked.agent_id), "reason": reason},
        )


def verdict(task: AgentTask, now: datetime | None = None) -> Verdict:
    """What the platform can conclude about the step from the database right now."""
    task = AgentTask.objects.get(pk=task.pk)
    now = now or timezone.now()
    if task.needs_attention:
        return Verdict("needs_attention", task.attention_reason)
    if task.state == AgentTask.State.SUCCEEDED:
        result = task.results.get(state=AgentTask.State.SUCCEEDED)
        return Verdict("succeeded", output=result.output or {})
    if task.state in (AgentTask.State.FAILED, AgentTask.State.REJECTED):
        result = task.results.get(state=task.state)
        stale = task.state == AgentTask.State.REJECTED and result.error_code == "stale_fence"
        if stale and task.type not in OBSERVATION_TYPES:
            flag(
                task, "stale_fence"
            )  # the host is ahead of the platform's lease: not a plain failure
            return Verdict("needs_attention", "stale_fence")
        if _still_stopping(result.output):  # it will stop after we said it failed
            flag(task, "still_stopping")
            return Verdict("needs_attention", "still_stopping", result.output)
        return Verdict("failed", f"{task.state}: {result.error_code}", result.output)
    if now < task.expires_at + RESULT_GRACE:
        return Verdict("waiting")
    if task.last_offered_at is None:
        return Verdict("failed", "expired: the agent never asked for the task")
    if task.type in OBSERVATION_TYPES:  # reading changes nothing: nobody has to look
        return Verdict("failed", "no_result: the agent did not say how it ended")
    # Offered, then no terminal word by the deadline: the agent may have started, or finished and
    # been unable to say so. Only a person can tell.
    flag(task, "no_result")
    return Verdict("needs_attention", "no_result")


def _still_stopping(output: dict[str, Any] | None) -> bool:
    after = (output or {}).get("after")
    return isinstance(after, dict) and str(after.get("state")).startswith("deactivating")


def may_have_acted(task: AgentTask) -> bool:
    """False when the host certainly did nothing: the agent refused the task or never got it."""
    task = AgentTask.objects.get(pk=task.pk)
    return task.state != AgentTask.State.REJECTED and task.last_offered_at is not None


def lease_ttl(steps: int) -> timedelta:
    """How long the leases of an operation of `steps` steps last: they run one after the other."""
    return steps * (task_ttl() + LEASE_GRACE)


def watching_ttl(effects: list[dict[str, Any]]) -> timedelta:
    """What the jobs of these steps add to that: the longest time of each, and its last question."""
    longest = [timedelta(seconds=e["watch"]["longest_seconds"]) for e in effects if "watch" in e]
    return sum(longest, lease_ttl(len(longest)))


def release_unused(operation: Operation) -> None:
    """Release what the operation leased for steps that never got a task: nothing happened to those
    resources, so nobody has to reconcile them. Call it where the operation ends."""
    used = AgentTask.objects.filter(operation=operation).values("resource")
    unused = ResourceLease.objects.filter(operation=operation, released_at__isnull=True).exclude(
        resource__in=used
    )
    if resources := list(unused.values_list("resource", flat=True)):
        leases.release(operation, resources)


def withdraw(operation: Operation, *, offered: bool = False) -> None:
    """The agent gets no task of this operation any more; call it where the operation ends as
    failed. One it never fetched did nothing, so its lease goes too, unless a job may run there
    (then it was a question about that job, or the request to stop it). `offered` withdraws the ones
    it fetched without a word as well, which would be offered again; those leases stay."""
    now = timezone.now()
    kept = running_jobs(operation)
    waiting = AgentTask.objects.filter(
        operation=operation, state=AgentTask.State.PENDING, expires_at__gt=now
    )
    # the row lock orders this and `offer_next`: a task is withdrawn or offered, never both
    for task in waiting.filter(last_offered_at__isnull=True).select_for_update():
        AgentTask.objects.filter(pk=task.pk).update(expires_at=now)
        if task.resource not in kept:
            leases.release(operation, [task.resource])
    if offered:
        waiting.update(expires_at=now)


def service_results(operation: Operation) -> dict[str, str]:
    """For the audit: the services of a service operation, and what became of each."""
    if not operation.action_type.startswith("core.service."):
        return {}
    given = AgentTask.objects.filter(operation=operation, last_offered_at__isnull=False)
    words = {t.step_id: str(t.status).replace("_", " ") for t in given}
    effects = services.latest_revision(operation).content["effects"]
    return {"services": services.service_names(effects, words)}


def release_if_clean(task: AgentTask, v: Verdict) -> None:
    """Release the lease once the outcome is definite and the platform accepted it as current.
    Anything uncertain keeps it: it then expires, and the sweep flags the resource for
    reconciliation, which is the point (decision 0026)."""
    if v.outcome in ("succeeded", "failed"):
        leases.release(task.operation, [task.resource])
