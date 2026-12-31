"""What an administrator may do with an operation that needs attention (decision 0136).

Close it as failed (never as succeeded), or retry it: a new run of the same plan that reuses the
step's task id, so the agent's journal answers for anything it already did. A retry is refused
when nobody can say whether the step's effect happened; `retry_blocker` is the one table.
"""

from typing import Any

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.audit import services as audit
from base.configuration import values
from fleet.agents.models import AgentTask
from fleet.agents.steps import (
    RESULT_GRACE,
    release_unused,
    running_jobs,
    service_results,
    withdraw,
)
from fleet.operations import approvals, decisions, leases, outbox, services
from fleet.operations.actions import agent_step
from fleet.operations.models import Operation, OutboxEvent, ResourceFence, ResourceLease

S = Operation.State
DONE = (AgentTask.State.SUCCEEDED, AgentTask.State.FAILED, AgentTask.State.REJECTED)


def _gate(ctx: AuthorityContext, operation: Operation, wrong_state: str) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR_ROLE_REQUIRED
    return None if operation.state == S.NEEDS_ATTENTION else wrong_state


def check_fail(ctx: AuthorityContext, operation: Operation) -> str | None:
    return _gate(ctx, operation, reasons.FAIL_STATE)


def check_retry(ctx: AuthorityContext, operation: Operation) -> str | None:
    # shortcut: a needs-attention agent operation costs about three queries per list row; fine
    # while that state is rare, batch the tasks if lists of them grow.
    return _gate(ctx, operation, reasons.RETRY_STATE) or retry_blocker(operation)


def retry_blocker(operation: Operation) -> str | None:
    """Why a retry would not be safe, or None. Read-only. Rows (see decision 0136):

    no task yet                      -> run it (refused while its resource awaits reconciliation)
    task flagged needs attention     -> refused: unknown or untrusted outcome
    task succeeded / failed / rejected, unflagged -> replay: the recorded outcome comes back
    task offered, no final word yet  -> resume polling while its deadline allows, else refused
    task never offered               -> run it, if the lease it was issued under is still live
    """
    if operation.action_type.startswith("core.service."):
        return reasons.RETRY_SERVICE
    if operation.action_type != "agent.noop_marker":
        return reasons.RETRY_NO_STEP
    content = services.latest_revision(operation).content
    step = agent_step(content["targets"], content["arguments"])
    task = AgentTask.objects.filter(operation=operation, step_id=step["step_id"]).first()
    if task is None:
        blocked = ResourceFence.objects.filter(resource=step["resource"], needs_reconciliation=True)
        return reasons.RETRY_BLOCKED if blocked.exists() else None
    if task.needs_attention:
        return reasons.RETRY_UNKNOWN
    if task.state in DONE:
        return None
    if task.last_offered_at is None:
        live = leases.check_fence(task.resource, task.fencing_generation)
        return None if live else reasons.RETRY_LEASE
    return None if timezone.now() < task.expires_at + RESULT_GRACE else reasons.RETRY_UNKNOWN


def _refuse(why: str, ctx_denied: str) -> Exception:
    if why == ctx_denied:
        return PermissionDenied(why)
    return approvals.OperationConflict(why)


def blocked_resources(operation: Operation) -> list[str]:
    """Resources this operation held that now await an administrator's reconciliation."""
    held = ResourceLease.objects.filter(operation=operation).values("resource")
    fences = ResourceFence.objects.filter(needs_reconciliation=True, resource__in=held)
    return sorted(fences.values_list("resource", flat=True))


@audit.audit_denial("operation.fail_denied", "operations.operation")
@transaction.atomic
def fail_by_hand(actor: User, operation: Operation, note: Any) -> Operation:
    """needs_attention -> failed. Releases the leases of steps with a settled word, as a normal
    failure does; a lease whose step is unknown stays, expires and is flagged for `reconcile`. One
    whose job may still run is flagged now: it would last for hours, and the person who closes the
    operation is the one who can look."""
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    if why := check_fail(AuthorityContext.for_user(actor), operation):
        raise _refuse(why, reasons.ADMINISTRATOR_ROLE_REQUIRED)
    note = decisions.written(note, "note")
    for task in AgentTask.objects.filter(
        operation=operation, state__in=DONE, needs_attention=False
    ).exclude(resource__in=running_jobs(operation)):
        leases.release(operation, [task.resource])
    withdraw(operation, offered=True)
    release_unused(operation)
    leases.give_up(operation, running_jobs(operation))
    operation = services.transition(operation, S.FAILED)
    audit.record(
        actor,
        "operation.failed_by_hand",
        operation,
        client=services.audit_client(operation),
        detail={"note": note, **service_results(operation)},
    )
    return operation


@audit.audit_denial("operation.retry_denied", "operations.operation")
@transaction.atomic
def retry_operation(actor: User, operation: Operation) -> Operation:
    """A new run of the same plan under a new workflow id (`attempt-n`). A still-valid approval
    goes to the new run as a signal; a lapsed one sends the operation back to approval."""
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    if why := check_retry(AuthorityContext.for_user(actor), operation):
        raise _refuse(why, reasons.ADMINISTRATOR_ROLE_REQUIRED)
    attempt = (
        OutboxEvent.objects.filter(
            operation=operation, kind=OutboxEvent.Kind.START_WORKFLOW
        ).count()
        + 1
    )
    values.forget()  # a stale "on" would destroy a good approval
    if values.settings_value(approvals.MUST_DIFFER):
        approvals.drop_own_approvals(actor, operation)
    approval = approvals.current_valid_approval(operation)
    operation = services.transition(operation, S.QUEUED if approval else S.WAITING_FOR_APPROVAL)
    outbox.enqueue_start(operation, attempt)
    if approval is not None:
        outbox.enqueue_approval_signal(operation, approval)
    audit.record(
        actor,
        "operation.retried",
        operation,
        client=services.audit_client(operation),
        detail={"attempt": attempt, "approval_kept": approval is not None},
    )
    return operation


def operations_with_blocked_resources(ids: list[Any]) -> set[Any]:
    """One query for a whole page: which of these operations held a resource that now waits."""
    flagged = ResourceFence.objects.filter(needs_reconciliation=True).values("resource")
    leased = ResourceLease.objects.filter(operation_id__in=ids, resource__in=flagged)
    return set(leased.values_list("operation_id", flat=True))


def check_reconcile(ctx: AuthorityContext, operation: Operation, blocked: set[Any]) -> str | None:
    """Offered beside an operation that held a blocked resource (`blocked` from the page query)."""
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR_ROLE_REQUIRED
    return None if operation.pk in blocked else reasons.RECONCILE_NOTHING
