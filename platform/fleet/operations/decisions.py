"""Reject and cancel: the two ways a person ends a plan before its work starts (decision 0136).

Reject belongs to an approver (the approve check, MFA included); cancel to the requester, and of a
rejected operation also to an administrator, because the requester may have left. Both need a
written reason, invalidate every open approval and are audited. Cancel also tells the waiting
workflow, through the outbox, to end.

An operation whose job already runs on a server is asked to stop instead: by whoever may start that
job there, and the end of the job decides what became of it.
"""

from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.audit import services as audit
from base.audit.models import AuditEvent
from fleet.operations import approvals, outbox, services
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation, PlanRevision

S = Operation.State
MAX_TEXT = 500
# The states the transition map lets a plan leave for canceled, before any work has started.
CANCELABLE = frozenset({S.REQUESTED, S.PLANNING, S.WAITING_FOR_APPROVAL, S.QUEUED, S.REJECTED})


def written(value: Any, field: str) -> str:
    """The required reason or note: 1 to 500 characters once trimmed."""
    text = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(text) <= MAX_TEXT:
        raise ValidationError({field: [f"Write 1 to {MAX_TEXT} characters."]})
    return text


def check_deal_with(actor: User, operation: Operation, in_scope: bool) -> str | None:
    """The state first: only a failed one is then asked for its end and for the person's right."""
    if operation.state not in (S.FAILED, S.NEEDS_ATTENTION) or operation.dealt_with_at:
        return reasons.DEAL_WITH_STATE
    if Operation.objects.filter(Operation.ended(), pk=operation.pk).exists():
        return reasons.DEAL_WITH_ENDED
    if not (in_scope and services.could_request(actor, operation)):
        return reasons.DEAL_WITH_RIGHT
    return None


def stops_a_job(operation: Operation) -> bool:
    """A cancel now is a request to a job that runs."""
    action = ACTIONS.get(operation.action_type)
    return operation.state == S.RUNNING and action is not None and bool(action.cancel_task)


def check_cancel(
    ctx: AuthorityContext, actor: User, operation: Operation, in_scope: bool
) -> str | None:
    action = ACTIONS.get(operation.action_type)
    if action is not None and action.capability and stops_a_job(operation):
        may = in_scope and services.holds_capability(
            actor,
            action.capability,
            operation.action_type,
            operation.targets,
            services.latest_effects(operation),
        )
        return None if may else reasons.CANCEL_RIGHT
    # an administrator ends a rejected one too: whoever asked for it may be gone
    ends_rejected = ctx.is_administrator and operation.state == S.REJECTED
    if not (approvals.is_requester(actor, operation, in_scope) or ends_rejected):
        return reasons.CANCEL_PRINCIPAL
    if stops_a_job(operation):
        return None
    # not needs_approval: a revision or a relabel can leave a non-production operation waiting
    # (review F3)
    if action is not None and not (action.requires_approval or action.cancel_task):
        return action.uncancellable
    if action is None or operation.state not in CANCELABLE:
        return reasons.CANCEL_STATE
    return None


@audit.audit_denial("operation.reject_denied", "operations.operation")
@transaction.atomic
def reject(actor: User, operation: Operation, reason: Any) -> Operation:
    """Waiting for approval -> rejected. 403 without the approve check, 409 in another state."""
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    if why := approvals.check_reject(approvals.approval_context(actor), operation):
        if why == reasons.APPROVAL:
            raise PermissionDenied(why)
        raise approvals.OperationConflict(why)
    reason = written(reason, "reason")
    approvals.invalidate_open(actor, operation, "rejected")
    operation = services.transition(operation, S.REJECTED, actor)
    audit.record(
        actor,
        "operation.rejected",
        operation,
        client=services.audit_client(operation),
        detail={"reason": reason},
    )
    return operation


@audit.audit_denial("operation.cancel_denied", "operations.operation")
@transaction.atomic
def cancel(actor: User, operation: Operation, reason: Any) -> Operation:
    """The requester (or, once it is rejected, an administrator) ends the plan, or somebody who may
    asks its job to stop; the workflow is told in the same transaction."""
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    ctx = AuthorityContext.for_user(actor)
    in_scope = services.visible_operations(ctx).filter(pk=operation.pk).exists()
    if why := check_cancel(ctx, actor, operation, in_scope):
        if why in (reasons.CANCEL_PRINCIPAL, reasons.CANCEL_RIGHT):
            raise PermissionDenied(why)
        raise approvals.OperationConflict(why)
    reason = written(reason, "reason")
    running = stops_a_job(operation)
    if not running:
        approvals.invalidate_open(actor, operation, "canceled")
    operation = services.transition(operation, S.CANCELING if running else S.CANCELED, actor)
    audit.record(
        actor,
        "operation.cancel_requested" if running else "operation.canceled",
        operation,
        client=services.audit_client(operation),
        detail={"reason": reason},
    )
    outbox.enqueue_cancel_signal(operation)
    return operation


def rejection_reasons(operations: list[Operation]) -> dict[str, str]:
    """The latest reason given for each rejected operation, from its audit event; also for one that
    was cancelled after that, unless its plan was revised in between."""
    rejected = [str(op.pk) for op in operations if op.state in (S.REJECTED, S.CANCELED)]
    events = AuditEvent.objects.filter(
        action="operation.rejected", target_type="operations.operation", target_id__in=rejected
    ).order_by("occurred_at", "pk")
    revised = PlanRevision.objects.filter(
        operation__in=[op.pk for op in operations if op.state == S.CANCELED]
    )
    since = {str(revision.operation_id): revision.created_at for revision in revised.order_by("pk")}
    return {
        event.target_id: event.detail.get("reason", "")
        for event in events
        if event.target_id not in since or event.occurred_at > since[event.target_id]
    }


@audit.audit_denial("operation.deal_with_denied", "operations.operation")
@transaction.atomic
def deal_with(actor: User, operation: Operation, note: Any) -> Operation:
    """Take a failed operation, or one that needs attention, off Attention. Nothing else changes:
    no state, no lock, no turn."""
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    ctx = AuthorityContext.for_user(actor)
    in_scope = services.visible_operations(ctx).filter(pk=operation.pk).exists()
    if why := check_deal_with(actor, operation, in_scope):
        if why == reasons.DEAL_WITH_RIGHT:
            raise PermissionDenied(why)
        raise approvals.OperationConflict(why)
    note = written(note, "note") if note else ""
    operation.dealt_with_at, operation.dealt_with_by = timezone.now(), actor
    # not `updated_at`: it says when the operation failed
    operation.dealt_with_note = note
    operation.save(update_fields=["dealt_with_at", "dealt_with_by", "dealt_with_note"])
    audit.record(
        actor,
        "operation.dealt_with",
        operation,
        client=services.audit_client(operation),
        detail={"note": note},
    )
    return operation
