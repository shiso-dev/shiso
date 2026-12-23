"""Approvals bound to an exact plan revision.

Creating an operation never approves it; `approve_operation` is a separate, explicit call, open to
a human whose live grants give `approve_prod_change` over EVERY target (self-approval included).
An approval is *stored* once and *judged* live by `approval_is_valid`, so losing the grant, MFA
or the 24 h window ends it without any hook. Only a new plan revision invalidates explicitly.
"""

from datetime import datetime
from typing import Any

from allauth.mfa.base.forms import BaseAuthenticateForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from base.accounts import action_reasons as reasons
from base.accounts import permission_keys
from base.accounts.authority import AuthorityContext, covers_targets, has_capability
from base.accounts.models import User
from base.accounts.services import has_totp
from base.audit import services as audit
from fleet.operations import outbox, services
from fleet.operations.actions import ACTIONS, needs_approval, production_class
from fleet.operations.models import Approval, Operation, PlanRevision, approval_lifetime

S = Operation.State
APPROVE = permission_keys.APPROVE_PROD_CHANGE


def approval_context(actor: User) -> AuthorityContext:
    if actor.is_service_account:
        return AuthorityContext(user_id=actor.pk)
    return AuthorityContext.for_user(actor, APPROVE, frozenset({"all", "assigned"}))


def check_approve(ctx: AuthorityContext, operation: Operation) -> str | None:
    if not covers_targets(ctx, operation.targets):
        return reasons.APPROVAL
    action = ACTIONS.get(operation.action_type)
    if action is None or operation.state not in (S.WAITING_FOR_APPROVAL, S.QUEUED):
        return reasons.OPERATION_STATE
    # one that waits is decided also when its environment needs no approval any more
    if operation.state == S.QUEUED and not needs_approval(operation.action_type, operation.targets):
        return reasons.OPERATION_STATE
    return None


class WrongCode(PermissionDenied):
    """The two-step code for a production approval did not check out (400, audited as a denial)."""


def involves_production(operation: Operation) -> bool:
    """True when a target is a production environment, or a project or client that holds one."""
    return production_class(operation.action_type, operation.targets)


def check_fresh_code(actor: User, code: Any) -> None:
    """Decision 0147: allauth's own check (authenticator code or recovery code, rate-limited)."""
    if not has_totp(actor):
        raise ValidationError({"code": ["Set up two-step sign-in first."]})
    if not isinstance(code, str) or not code.strip():
        raise ValidationError({"code": ["Enter your two-step code to approve this."]})
    form = BaseAuthenticateForm(user=actor, data={"code": code.strip()})
    if not form.is_valid():
        raise WrongCode(form.errors["code"][0])


class OperationConflict(Exception):
    """The request is valid but the operation's state or plan revision does not allow it (409)."""


def _latest_number(operation: Operation) -> int:
    number: int = operation.plan_revisions.aggregate(n=models.Max("number"))["n"]
    return number


def approval_is_valid(approval: Approval, now: datetime | None = None) -> bool:
    return (
        approval.invalidated_at is None
        and approval.expires_at > (now or timezone.now())
        and approval.plan_revision.number == _latest_number(approval.operation)
        and has_capability(approval.approver, APPROVE, approval.operation.targets)
    )


def current_valid_approval(operation: Operation) -> Approval | None:
    """A valid approval of the operation's latest plan revision, newest first, or None."""
    live = operation.approvals.filter(
        invalidated_at=None, plan_revision__number=_latest_number(operation)
    ).select_related("operation", "plan_revision", "approver")
    return next((a for a in live.order_by("-approved_at") if approval_is_valid(a)), None)


def _invalidate(actor: User, approval: Approval, reason: str) -> None:
    approval.invalidated_at = timezone.now()
    approval.invalidation_reason = reason
    approval.save(update_fields=["invalidated_at", "invalidation_reason"])
    audit.record(
        actor,
        "approval.invalidated",
        approval.operation,
        client=services.audit_client(approval.operation),
        detail={"plan_revision": approval.plan_revision.number, "reason": reason},
    )


@audit.audit_denial("approval.denied", "operations.operation")
@transaction.atomic
def approve_operation(
    actor: User, operation: Operation, plan_revision: Any, code: Any = None
) -> Approval:
    """Approve the operation's LATEST plan revision; returns the (possibly existing) approval.

    A production operation needs a fresh two-step `code` (decision 0147), also on a trusted browser.
    So does every service operation: its target may be production again when it runs.
    Raises PermissionDenied (403, audited), WrongCode (a PermissionDenied: the API answers 400),
    ValidationError (400) for a malformed revision number or a missing code, OperationConflict
    (409) for a stale revision or a state that cannot be approved.
    """
    if type(plan_revision) is not int:
        raise ValidationError({"plan_revision": ["Expected the plan revision number."]})
    operation = Operation.objects.select_for_update().get(pk=operation.pk)  # serialises approvers
    if reason := check_approve(approval_context(actor), operation):
        if reason == reasons.APPROVAL:
            raise PermissionDenied(reason)
        raise OperationConflict(reason)
    revision = services.latest_revision(operation)
    if plan_revision != revision.number:
        raise OperationConflict(f"The latest plan revision is {revision.number}.")
    if ACTIONS[operation.action_type].non_production_exempt or involves_production(operation):
        check_fresh_code(actor, code)
    now = timezone.now()
    existing = operation.approvals.filter(
        plan_revision=revision, approver=actor, invalidated_at=None
    ).first()
    if existing is not None:
        if approval_is_valid(existing, now):
            return existing  # idempotent: the same approver asking again
        _invalidate(actor, existing, "expired")  # frees the one-live-approval slot
    approval = Approval.objects.create(
        operation=operation,
        plan_revision=revision,
        plan_digest=revision.digest,
        approver=actor,
        approved_at=now,
        expires_at=now + approval_lifetime(),
    )
    audit.record(
        actor,
        "approval.granted",
        operation,
        client=services.audit_client(operation),
        detail={"plan_revision": revision.number},
    )
    outbox.enqueue_approval_signal(operation, approval)  # same transaction as the approval row
    if operation.state == S.WAITING_FOR_APPROVAL:
        services.transition(operation, S.QUEUED, actor)
    return approval


REVISABLE = frozenset({S.REQUESTED, S.PLANNING, S.WAITING_FOR_APPROVAL, S.QUEUED, S.REJECTED})


def check_reject(ctx: AuthorityContext, operation: Operation) -> str | None:
    """Rejecting asks what approving asks (scope, role, MFA), but only while it waits."""
    if reason := check_approve(ctx, operation):
        return reason
    return None if operation.state == S.WAITING_FOR_APPROVAL else reasons.REJECT_STATE


def is_requester(actor: User, operation: Operation, in_scope: bool) -> bool:
    return operation.principal_id == actor.pk and in_scope


def check_revise(actor: User, operation: Operation, in_scope: bool) -> str | None:
    """Only the requester, while still in scope, and only while the plan is not final."""
    if not is_requester(actor, operation, in_scope):
        return reasons.PLAN_PRINCIPAL
    return None if operation.state in REVISABLE else reasons.REVISE_STATE


@transaction.atomic
def revise_plan(actor: User, operation: Operation, arguments: Any) -> PlanRevision:
    """Re-validate and re-plan; store revision n+1, invalidate earlier approvals, and send a
    queued or rejected operation back to waiting_for_approval. An unchanged plan returns the
    latest revision, except from rejected, where sending it again unchanged is refused.

    Only the operation's principal may revise, and only while it is still in scope.
    """
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    visible = services.visible_operations(AuthorityContext.for_user(actor))
    in_scope = visible.filter(pk=operation.pk).exists()
    if not is_requester(actor, operation, in_scope):
        raise PermissionDenied(reasons.PLAN_PRINCIPAL)
    if reason := check_revise(actor, operation, in_scope):
        raise OperationConflict(reason)
    arguments = ACTIONS[operation.action_type].validate(arguments)
    content = services.plan_content(operation.action_type, operation.targets, arguments, actor)
    digest = services.sha256_hex(content)
    latest = services.latest_revision(operation)
    if digest == latest.digest:
        if operation.state == S.REJECTED:
            raise OperationConflict(reasons.PLAN_UNCHANGED)
        return latest
    revision = PlanRevision.objects.create(
        operation=operation, number=latest.number + 1, content=content, digest=digest
    )
    audit.record(
        actor,
        "operation.plan_revised",
        operation,
        client=services.audit_client(operation),
        detail={"plan_revision": revision.number},
    )
    for approval in operation.approvals.filter(invalidated_at=None).select_related("plan_revision"):
        _invalidate(actor, approval, "plan_revised")
    if operation.state in (S.QUEUED, S.REJECTED):
        services.transition(operation, S.WAITING_FOR_APPROVAL, actor)
    return revision


def invalidate_open(actor: User, operation: Operation, reason: str) -> None:
    for approval in operation.approvals.filter(invalidated_at=None).select_related("plan_revision"):
        _invalidate(actor, approval, reason)
