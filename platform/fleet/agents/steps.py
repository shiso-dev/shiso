"""One workflow step run by an agent: lease, task, verdict.

The workflow activity `run_agent_task` (workflows/activities.py) calls these; they keep the
decisions in the agents layer and read the database only, never Temporal (decision 0019).

A step issues at most one task (`agenttask_one_per_step`), under the lease the operation holds on
the task's resource (a mutation; an observation takes no lease), so a retried activity finds its
task instead of making another. The verdict reads `AgentTask.status`, never `state`, so a stale
fence or an interrupted mutation can never present as success (agent-v1.md section 11).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from base.configuration.values import settings_value
from fleet.agents.models import Agent, AgentTask, Host
from fleet.agents.tasks import OBSERVATION_TYPES, issue_task
from fleet.operations import leases
from fleet.operations.actions import needs_approval
from fleet.operations.models import Approval, Operation

# The lease must outlive the task and its reporting (section 11): an expired lease reads as stale.
LEASE_GRACE = timedelta(minutes=5)
# After `expires_at` the agent cannot start the task any more; this much longer is allowed for a
# late report before the platform stops waiting.
RESULT_GRACE = timedelta(seconds=30)


def task_ttl() -> timedelta:
    return timedelta(seconds=int(settings_value("fleet.task_ttl_seconds")))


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
    Raises `leases.LeaseConflict` while another operation holds the resource, ValidationError
    when the host has no active agent or the operation has no live approval."""
    existing = AgentTask.objects.filter(operation=operation, step_id=step_id).first()
    if existing is not None:
        return existing
    host = Host.objects.get(pk=host_id)
    agent = Agent.objects.filter(host=host, revoked_at__isnull=True).first()
    if agent is None:
        raise ValidationError("The host has no active agent.")
    approval = (
        Approval.objects.filter(operation=operation, invalidated_at__isnull=True)
        .order_by("-approved_at", "-pk")
        .first()
    )
    if approval is not None:
        authority_ref = f"approval:{approval.pk}"
    elif not needs_approval(operation.action_type, operation.targets):
        authority_ref = (
            f"operation:{operation.pk}"  # read-only: the request itself is the authority
        )
    else:
        raise ValidationError("The operation has no live approval.")
    ttl = task_ttl()
    try:
        with transaction.atomic():
            # An observation changes nothing, so it takes no lease and is not fenced (generation 0):
            # a lost scan then cannot block its host (agent-v1.md section 11).
            generation = 0
            if task_type not in OBSERVATION_TYPES:
                generation = leases.acquire(operation, [resource], ttl + LEASE_GRACE)[resource]
            return issue_task(
                agent=agent, operation=operation, step_id=step_id, type=task_type, type_version=1,
                args=args, resource=resource, fencing_generation=generation,
                authority_ref=authority_ref, ttl=ttl,
            )  # fmt: skip
    except IntegrityError:  # two attempts raced; the constraint kept the first
        return AgentTask.objects.get(operation=operation, step_id=step_id)


@dataclass(frozen=True)
class Verdict:
    outcome: str  # "waiting" | "succeeded" | "failed" | "needs_attention"
    reason: str = ""
    output: dict[str, Any] | None = None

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
        if task.state == AgentTask.State.REJECTED and result.error_code == "stale_fence":
            flag(
                task, "stale_fence"
            )  # the host is ahead of the platform's lease: not a plain failure
            return Verdict("needs_attention", "stale_fence")
        return Verdict("failed", f"{task.state}: {result.error_code}")
    if now < task.expires_at + RESULT_GRACE:
        return Verdict("waiting")
    if task.last_offered_at is None:
        return Verdict("failed", "expired: the agent never asked for the task")
    # Offered, then no terminal word by the deadline: the agent may have started, or finished and
    # been unable to say so. Only a person can tell.
    flag(task, "no_result")
    return Verdict("needs_attention", "no_result")


def release_if_clean(task: AgentTask, v: Verdict) -> None:
    """Release the lease once the outcome is definite and the platform accepted it as current.
    Anything uncertain keeps it: it then expires, and the sweep flags the resource for
    reconciliation, which is the point (decision 0026)."""
    if v.outcome in ("succeeded", "failed"):
        leases.release(task.operation, [task.resource])
