"""Reject and cancel: the two ways a person ends a plan before its work starts (decision 0136).

Reject belongs to an approver (the approve check, MFA included); cancel to the requester. Both
need a written reason, invalidate every open approval and are audited. Cancel also tells the
waiting workflow, through the outbox, to end.
"""

from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.audit import services as audit
from base.audit.models import AuditEvent
from fleet.operations import approvals, outbox, services
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation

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


def check_cancel(actor: User, operation: Operation, in_scope: bool) -> str | None:
    if not approvals.is_requester(actor, operation, in_scope):
        return reasons.CANCEL_PRINCIPAL
    action = ACTIONS.get(operation.action_type)
    if (
        action is None
        or not action.requires_approval  # not needs_approval: a revision or a relabel can leave
        or operation.state not in CANCELABLE  # a non-production operation waiting (review F3)
    ):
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
    """The requester ends the plan; the workflow is told in the same transaction."""
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    in_scope = (
        services.visible_operations(AuthorityContext.for_user(actor))
        .filter(pk=operation.pk)
        .exists()
    )
    if not approvals.is_requester(actor, operation, in_scope):
        raise PermissionDenied(reasons.CANCEL_PRINCIPAL)
    if why := check_cancel(actor, operation, in_scope):
        raise approvals.OperationConflict(why)
    reason = written(reason, "reason")
    approvals.invalidate_open(actor, operation, "canceled")
    operation = services.transition(operation, S.CANCELED, actor)
    audit.record(
        actor,
        "operation.canceled",
        operation,
        client=services.audit_client(operation),
        detail={"reason": reason},
    )
    outbox.enqueue_cancel_signal(operation)
    return operation


def rejection_reasons(operations: list[Operation]) -> dict[str, str]:
    """The latest reason given for each rejected operation, from its audit event."""
    rejected = [str(op.pk) for op in operations if op.state == S.REJECTED]
    events = AuditEvent.objects.filter(
        action="operation.rejected", target_type="operations.operation", target_id__in=rejected
    ).order_by("occurred_at", "pk")
    return {event.target_id: event.detail.get("reason", "") for event in events}
