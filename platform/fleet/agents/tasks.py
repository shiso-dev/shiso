"""Issuing tasks to an agent, offering them, accepting results (agent-v1.md sections 6.3, 6.4, 11).

The platform decides; this module never executes anything. A result is stored exactly as reported
(only an action may keep back what it does not believe of an answer about its job, `job_answers`);
a stale fence or an interrupted mutation makes the task `needs_attention`, never a plain success.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from base.audit import services as audit
from fleet.agents import protocol
from fleet.agents.job_answers import storable
from fleet.agents.models import Agent, AgentTask, AgentTaskResult
from fleet.agents.protocol import ProtocolError
from fleet.operations import leases
from fleet.operations.models import Operation

REOFFER_AFTER = timedelta(seconds=30)  # section 6.3
MAX_TASK_LIFETIME = timedelta(hours=24)
# Whether a type mutates is decided here, never by the envelope (section 11). Anything not listed
# is treated as a mutation, which fails closed. v1: host.facts and the four read-only discover.*
# types (decision 0038) observe, noop.marker mutates.
OBSERVATION_TYPES = frozenset(
    {
        "host.facts",
        "discover.systemd",
        "discover.compose",
        "discover.odoo_files",
        "discover.edge",
        "core.backup.status",
        "core.deploy.check",
        "core.setup.look",
        "core.deploy.facts",
        "core.fetch.status",
        "core.transfer.status",
        "core.place.status",
    }
)
# state reported -> the states that may follow it (section 10.1); "pending" is "nothing reported"
SUCCESSORS = {
    AgentTask.State.PENDING: {"accepted", "rejected"},
    AgentTask.State.ACCEPTED: {"started", "rejected"},
    AgentTask.State.STARTED: {"succeeded", "failed"},
}


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def envelope(task: AgentTask) -> dict[str, Any]:
    """The task as the agent receives it (task-envelope.json)."""
    return {
        "task_id": str(task.pk),
        "agent_id": str(task.agent_id),
        "protocol": task.protocol,
        "type": task.type,
        "type_version": task.type_version,
        "operation_id": str(task.operation_id),
        "step_id": task.step_id,
        "args": task.args,
        "args_sha256": task.args_sha256,
        "resource": task.resource,
        "fencing_generation": task.fencing_generation,
        "authority_ref": task.authority_ref,
        "issued_at": _timestamp(task.issued_at),
        "expires_at": _timestamp(task.expires_at),
    }


def issue_task(
    *,
    agent: Agent,
    operation: Operation,
    step_id: str,
    type: str,
    type_version: int,
    args: dict[str, Any],
    resource: str,
    fencing_generation: int,
    authority_ref: str,
    ttl: timedelta,
) -> AgentTask:
    """Create a task bound to `agent`. Raises ValidationError for anything the contract refuses:
    a revoked agent, a mutation with generation 0, a lifetime over 24 h or an invalid envelope."""
    if agent.revoked_at is not None:
        raise ValidationError("The agent is revoked.")
    version = protocol.common_version(agent.protocol_min, agent.protocol_max)
    if version is None:
        raise ValidationError(
            "agent_protocol_unsupported: the agent's protocol range is outside the accepted one."
        )
    if type not in OBSERVATION_TYPES and not protocol.can_mutate(
        agent.protocol_min, agent.protocol_max
    ):
        raise ValidationError(
            "agent_protocol_unsupported: the agent is outside the protocol range that may be "
            "given mutations; observations are still allowed."
        )
    if type not in OBSERVATION_TYPES and fencing_generation == 0:
        raise ValidationError("A mutating task needs the lease generation, not 0.")
    if not timedelta(seconds=1) <= ttl <= MAX_TASK_LIFETIME:
        raise ValidationError("A task lives between 1 second and 24 hours.")
    try:
        args_sha256 = hashlib.sha256(protocol.canonical_json(args)).hexdigest()
    except ValueError as exc:
        raise ValidationError(f"args break a contract limit: {exc}") from None
    issued = timezone.now().replace(microsecond=0)
    task = AgentTask(
        agent=agent, operation=operation, step_id=step_id, type=type, type_version=type_version,
        args=args, args_sha256=args_sha256, resource=resource, protocol=version,
        fencing_generation=fencing_generation, authority_ref=authority_ref,
        issued_at=issued, expires_at=issued + timedelta(seconds=int(ttl.total_seconds())),
    )  # fmt: skip
    problem = protocol.schema_problem("task-envelope.json", envelope(task))
    if problem:
        raise ValidationError(f"The envelope breaks the schema: {problem}.")
    task.save()
    return task


def offer_next(agent: Agent) -> AgentTask | None:
    """The oldest unexpired task of this agent that it has not acknowledged and that has not been
    offered in the last 30 seconds (so an immediate re-poll yields the next one). Marks it offered.
    """
    now = timezone.now()
    # Not a revoked agent, whose request may have passed the signature check just before.
    queue = AgentTask.objects.select_for_update(skip_locked=True, of=("self",)).filter(
        agent=agent,
        agent__revoked_at=None,
        state=AgentTask.State.PENDING,
        expires_at__gt=now,
    )
    if not protocol.can_mutate(agent.protocol_min, agent.protocol_max):
        queue = queue.filter(type__in=OBSERVATION_TYPES)  # observations only (section 3)
    with transaction.atomic():
        task = (
            queue.filter(
                Q(last_offered_at__isnull=True) | Q(last_offered_at__lte=now - REOFFER_AFTER)
            )
            .order_by("issued_at", "pk")
            .first()
        )
        if task is not None:
            task.last_offered_at = now
            task.save(update_fields=["last_offered_at"])
    return task


def _same(existing: AgentTaskResult, body: dict[str, Any]) -> bool:
    return (
        existing.output == body["output"]
        and existing.error_code == (body["error_code"] or "")
        and existing.journal_seq == body["journal_seq"]
    )


def _fence_of(task: AgentTask) -> Any:
    if task.type in OBSERVATION_TYPES:
        return AgentTaskResult.Fence.NOT_APPLICABLE
    if leases.check_fence(task.resource, task.fencing_generation):
        return AgentTaskResult.Fence.CURRENT
    return AgentTaskResult.Fence.STALE


def _attention_reason(agent: Agent, task: AgentTask, fence: Any, body: dict[str, Any]) -> str:
    """Why a reported state needs an operator, or "" when it does not."""
    if task.type not in OBSERVATION_TYPES and not protocol.can_mutate(
        agent.protocol_min, agent.protocol_max
    ):
        return "agent_protocol_unsupported"  # stored as reported, never a success (section 3)
    if fence == AgentTaskResult.Fence.STALE:
        return "stale_fence"
    if (
        body["state"] == "failed"
        and body["error_code"] == "interrupted"
        and task.type not in OBSERVATION_TYPES  # nothing to be unsure of: a plain failure
    ):
        return "interrupted"  # a mutation's outcome is unknown (section 10.3)
    return ""


def _duplicate_fence(task: AgentTask, body: dict[str, Any]) -> str | None:
    """The fence of the same state reported before; a differing report is a conflict."""
    existing = task.results.filter(state=body["state"]).first()
    if existing is None:
        return None
    if _same(existing, body):  # the fence stays what it was when first accepted
        return existing.fence
    raise ProtocolError("result_conflict", "This state was reported differently before.", 409)


def _check_transition(task: AgentTask, body: dict[str, Any]) -> None:
    state = body["state"]
    last_seq = task.results.aggregate(m=Max("journal_seq"))["m"] or 0
    if state not in SUCCESSORS.get(AgentTask.State(task.state), set()) or (
        body["journal_seq"] <= last_seq
    ):
        raise ProtocolError("invalid_transition", f"{state} cannot follow {task.state}.", 409)


def record_result(agent: Agent, task_id: str, body: dict[str, Any]) -> tuple[str, str]:
    """Store one reported state; returns `(status, fence)` as in section 6.4. `body` passed the
    task-result schema. Order: binding, path, duplicate, conflict, transition, fence."""
    if not protocol.UUID_RE.fullmatch(task_id):
        raise ProtocolError("task_not_found", "No such task.", 404)
    with transaction.atomic():
        task = AgentTask.objects.select_for_update().filter(pk=task_id, agent=agent).first()
        if task is None:
            raise ProtocolError("task_not_found", "No such task.", 404)
        if body["task_id"] != task_id:
            raise ProtocolError("bad_request", "task_id in the body differs from the path.")
        body = {**body, "output": storable(task, body["output"])}
        if (duplicate := _duplicate_fence(task, body)) is not None:
            return "duplicate", duplicate
        _check_transition(task, body)
        fence = _fence_of(task)
        AgentTaskResult.objects.create(
            task=task, state=body["state"], output=body["output"],
            error_code=body["error_code"] or "", journal_seq=body["journal_seq"], fence=fence,
        )  # fmt: skip
        task.state = body["state"]
        reason = _attention_reason(agent, task, fence, body)
        if reason and not task.needs_attention:
            task.needs_attention, task.attention_reason = True, reason
            audit.record(
                None,
                "agent_task.needs_attention",
                task,
                detail={"agent_id": str(agent.pk), "reason": reason},
            )
        task.save(update_fields=["state", "needs_attention", "attention_reason"])
    return "recorded", str(fence)
