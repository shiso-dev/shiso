"""Secrets for a job that starts on a server (agent-v1.md section 6.6).

The agent asks with the task's number and nothing else. What it gets is decided by the function the
operation's action names (`Action.secrets`), so no request can name a secret. It is answered only
while that start is under way; every other case reads the same to the caller and is audited.
"""

import re

from django.db import transaction

from base.audit import services as audit
from base.audit.models import AuditEvent
from fleet.agents.models import Agent, AgentTask
from fleet.agents.protocol import UUID_RE, ProtocolError
from fleet.operations import leases
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation

MAX_VALUES = 16
MAX_VALUE_BYTES = 8 * 1024
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}", re.ASCII)
# The agent reports in the background, so while it asks SHISO may know any of these.
UNDER_WAY = (AgentTask.State.PENDING, AgentTask.State.ACCEPTED, AgentTask.State.STARTED)


def _refusal(agent: Agent, task: AgentTask | None) -> str:
    """Why this agent gets nothing for this task now, for the audit log; "" when it does."""
    if agent.wrong_host:
        return "wrong_host"
    if task is None:
        return "not_its_task"
    if task.last_offered_at is None or task.state not in UNDER_WAY or task.needs_attention:
        return "start_not_under_way"
    if task.operation.state != Operation.State.RUNNING:
        return "operation_not_running"
    if not leases.check_fence(task.resource, task.fencing_generation):
        return "lease_not_held"
    return ""


def _values(task: AgentTask) -> dict[str, str]:
    action = ACTIONS.get(task.operation.action_type)
    try:
        values = action.secrets(task.operation, task) if action and action.secrets else {}
    except Exception as exc:  # its text may quote a value, and the error log keeps texts
        raise RuntimeError(
            f"The secrets of {task.operation.action_type} cannot be read: {type(exc).__name__}"
        ) from None
    if len(values) > MAX_VALUES or not all(
        NAME_RE.fullmatch(name) and 0 < len(value.encode()) <= MAX_VALUE_BYTES
        for name, value in values.items()
    ):  # a bug of the module; the text goes to the error log, so it names nothing
        raise ValueError("The secrets of this action break the limits of the protocol.")
    return values


def give(agent: Agent, task_id: str) -> dict[str, str]:
    """The values for the job this task starts. Audited, whether given or not."""
    known = task_id if UUID_RE.fullmatch(task_id) else ""  # never the caller's own text
    task = None
    try:
        with transaction.atomic():  # the row lock: no result of the start is stored meanwhile
            own = AgentTask.objects.select_for_update(of=("self",)).filter(agent=agent)
            task = own.select_related("operation").filter(pk=known).first() if known else None
            reason = _refusal(agent, task)
            if task is not None and not reason:
                if values := _values(task):
                    audit.record(
                        None, "agent_task.secrets_given", task, detail={"agent_id": str(agent.pk)}
                    )
                    return values
                reason = "no_secrets"
    except Exception:  # a bug of the module: the answer is a 500, and the audit log says so too
        _refused(agent, task, known, "cannot_be_read", AuditEvent.Outcome.FAILED)
        raise
    _refused(agent, task, known, reason, AuditEvent.Outcome.DENIED)
    raise ProtocolError("task_not_found", "No secrets for this task.", 404)


def _refused(agent: Agent, task: AgentTask | None, known: str, reason: str, outcome: str) -> None:
    audit.record(
        None,
        "agent_task.secrets_refused",
        task or agent,
        outcome=outcome,
        detail={"agent_id": str(agent.pk), "task_id": known, "reason": reason},
    )
