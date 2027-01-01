"""Approvals bound to an exact plan revision.

Creating an operation never approves it; `approve_operation` is a separate, explicit call, open to
a human whose live grants give `approve_prod_change` over EVERY target and every other environment
the latest plan reaches; what nobody can place takes an administrator. Whoever asked may approve it
too, unless the setting "The approver must be someone else" is on (`is_own_request`).
An approval is *stored* once and *judged* live by `approval_is_valid`, so losing the grant, MFA
or the 24 h window ends it without any hook. Only a new plan revision invalidates explicitly.
"""

from datetime import datetime
from typing import Any

from allauth.mfa.base.forms import BaseAuthenticateForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone
from rest_framework.request import Request

from base.accounts import action_reasons as reasons
from base.accounts import permission_files, permission_keys
from base.accounts.authority import AuthorityContext, covers_targets, has_capability
from base.accounts.models import User
from base.accounts.scoping import authority_of
from base.accounts.services import has_totp, system_actors
from base.audit import services as audit
from base.configuration import values
from base.tenancy.models import Environment
from fleet.operations import outbox, services
from fleet.operations.actions import (
    ACTIONS,
    Targets,
    needs_approval,
    production_class,
    reach,
)
from fleet.operations.models import Approval, Operation, PlanRevision, approval_lifetime

S = Operation.State
APPROVE = permission_keys.APPROVE_PROD_CHANGE
# Work that has not begun: only there does "The approver must be someone else" judge an approval.
# What was allowed to begin goes on to its end; one that stops halfway is worse.
NOT_STARTED = (S.WAITING_FOR_APPROVAL, S.QUEUED)
MUST_DIFFER = "fleet.approver_must_differ"
FEW_APPROVERS = (
    "Fewer than two people can approve everywhere. "
    "Then an operation that the only approver asks for cannot be approved. "
    "Give somebody else the permission to approve everywhere, or switch this off."
)


def approval_context(actor: User, request: Request | None = None) -> AuthorityContext:
    """Where `actor` may approve. `request`: the one `actor` is asking with, for a page."""
    if actor.is_service_account:
        return AuthorityContext(user_id=actor.pk)
    levels = frozenset({"all", "assigned"})
    if request is None:
        return AuthorityContext.for_user(actor, APPROVE, levels)
    return authority_of(request, APPROVE, levels, fresh_in_writes=True)


def _covers_reach(ctx: AuthorityContext, targets: Targets, effects: list[dict[str, Any]]) -> bool:
    """The right over the targets and every environment the plan names; `unassigned` takes an
    administrator."""
    shared, unassigned = reach(effects)
    named = [{"type": "environment", "id": pk} for pk in shared]
    return (not unassigned or ctx.is_administrator) and covers_targets(ctx, [*targets, *named])


def is_own_request(user_id: int | None, operation: Operation) -> bool:
    """The setting is on and this person asked for the operation, or owns the service account that
    did. The setting is read first, so "off" costs nothing."""
    return bool(values.settings_value(MUST_DIFFER)) and user_id in _requester_ids(operation)


def _requester_ids(operation: Operation) -> tuple[int | None, ...]:
    return (operation.principal_id, operation.principal.service_account_owner_id)


def _approvers(excluded: tuple[int | None, ...] = ()) -> list[AuthorityContext]:
    """Every person who holds the permission to approve somewhere, by role or own exception."""
    people = User.objects.filter(is_active=True, is_service_account=False)
    people = people.exclude(pk__in=system_actors()).exclude(pk__in=[pk for pk in excluded if pk])
    held = AuthorityContext.for_people(people, APPROVE).values()
    return [ctx for ctx in held if ctx.holds(APPROVE, permission_files.ASSIGNED)]


def few_approvers_warning() -> str:
    """Said on the setting's form; nothing is refused (decision 0173)."""
    if not values.settings_value(MUST_DIFFER):
        return ""
    pks = Environment.objects.values_list("pk", flat=True)
    everywhere = [{"type": "environment", "id": pk} for pk in pks]
    # with no environment yet, only a right over everything is a right everywhere
    count = sum(c.is_administrator or covers_targets(c, everywhere) for c in _approvers())
    return FEW_APPROVERS if count < 2 else ""


def check_approve(ctx: AuthorityContext, operation: Operation) -> str | None:
    if reason := check_decide(ctx, operation):
        return reason
    return own_request_reason(operation) if is_own_request(ctx.user_id, operation) else None


def may_approve(ctx: AuthorityContext, operation: Operation) -> bool:
    """`check_approve` without the wording of a refusal, which costs queries for an own request."""
    return check_decide(ctx, operation) is None and not is_own_request(ctx.user_id, operation)


def own_request_reason(operation: Operation) -> str:
    """Why the requester cannot approve, and whether somebody else can."""
    # shortcut: asks every approver in turn, only for the requester's own rows while the setting is
    # on; keep the answer per page if lists of own operations get slow.
    others = _approvers(_requester_ids(operation))
    if any(check_decide(ctx, operation) is None for ctx in others):
        return reasons.SELF_APPROVAL
    return reasons.SELF_APPROVAL_NOBODY


def _too_late(operation: Operation) -> str:
    """One that waits for its turn is "Queued" to who reads it, so it is queued here too."""
    return reasons.DECIDED_TOO_LATE[S.QUEUED if operation.waits_for_turn else operation.state]


def check_decide(ctx: AuthorityContext, operation: Operation) -> str | None:
    """The role and the state: all that rejecting asks, and what approving asks first."""
    # the targets first: who has no right there needs no look at the plan
    if not covers_targets(ctx, operation.targets):
        return reasons.APPROVAL
    effects = services.latest_effects(operation)
    if not _covers_reach(ctx, operation.targets, effects):
        return reasons.APPROVAL
    if operation.state not in (S.WAITING_FOR_APPROVAL, S.QUEUED):
        return _too_late(operation)
    if operation.action_type not in ACTIONS:
        return reasons.OPERATION_STATE
    # one that waits is decided also when its environment needs no approval any more
    if operation.state == S.QUEUED and not needs_approval(
        operation.action_type, operation.targets, effects
    ):
        return reasons.DECIDED_TOO_LATE[operation.state]
    return None


class WrongCode(PermissionDenied):
    """The two-step code for a production approval did not check out (400, audited as a denial)."""


def involves_production(operation: Operation) -> bool:
    """Production class: see `production_class`."""
    effects = services.latest_effects(operation)
    return production_class(operation.action_type, operation.targets, effects)


def needs_code(operation: Operation) -> bool:
    """Whether approving asks for the two-step code. An action that can be exempt asks it also of
    one that waits: its environment may be production again when it runs."""
    action = ACTIONS.get(operation.action_type)
    if action is None:
        return False
    return involves_production(operation) or (
        action.non_production_exempt and operation.state == S.WAITING_FOR_APPROVAL
    )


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
    operation = approval.operation
    if operation.state in NOT_STARTED and is_own_request(approval.approver_id, operation):
        return False
    return approval_counts(approval, now)


def approval_counts(approval: Approval, now: datetime | None = None) -> bool:
    """`approval_is_valid` without the question who asked, for whoever has judged that already."""
    return (
        approval.invalidated_at is None
        and approval.expires_at > (now or timezone.now())
        and approval.plan_revision.number == _latest_number(approval.operation)
        and _still_may(approval)
    )


def _still_may(approval: Approval) -> bool:
    effects = approval.plan_revision.content.get("effects", [])
    shared, unassigned = reach(effects)
    named = [{"type": "environment", "id": pk} for pk in shared]
    targets = [*approval.operation.targets, *named]
    return has_capability(approval.approver, APPROVE, targets) and (
        not unassigned or approval_context(approval.approver).is_administrator
    )


def current_valid_approval(operation: Operation) -> Approval | None:
    """A valid approval of the operation's latest plan revision, newest first, or None."""
    live = operation.approvals.filter(
        invalidated_at=None, plan_revision__number=_latest_number(operation)
    ).select_related("operation", "plan_revision", "approver")
    return next((a for a in live.order_by("-approved_at") if approval_is_valid(a)), None)


OWN_REQUEST = "approver_is_requester"


def drop_own_approvals(actor: User, operation: Operation) -> None:  # call with the operation locked
    """Invalidate the requester's approvals once the setting has refused them: a kept one would be
    handed out again by `approve_operation` after switching off, and nothing would start. It does
    not read the setting: the caller's one reading decides, or an operation could be left queued."""
    own = operation.approvals.filter(invalidated_at=None, approver_id__in=_requester_ids(operation))
    for approval in own.select_related("plan_revision"):
        _invalidate(actor, approval, OWN_REQUEST)


def drop_own_approvals_at_start(actor: User, operation: Operation, approval_id: int) -> None:
    """Call with the operation locked, after the approval was judged. Work that starts on another
    person's approval must not have its tasks name the requester's, so that one goes while the
    setting is on. The one the work starts on always stays, also if the setting was switched on
    since it was judged."""
    if not approval_id or not values.settings_value(MUST_DIFFER):
        return
    if operation.approvals.get(pk=approval_id).approver_id not in _requester_ids(operation):
        drop_own_approvals(actor, operation)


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
    An existing one is signalled again unless its signal is still to be delivered: the worker may
    have refused the earlier one.

    `needs_code` says when a fresh two-step `code` is needed (decision 0147), also on a trusted
    browser.
    Raises PermissionDenied (403, audited), WrongCode (a PermissionDenied: the API answers 400),
    ValidationError (400) for a malformed revision number or a missing code, OperationConflict
    (409) for a stale revision or a state that cannot be approved.
    """
    if type(plan_revision) is not int:
        raise ValidationError({"plan_revision": ["Expected the plan revision number."]})
    operation = Operation.objects.select_for_update().get(pk=operation.pk)  # serialises approvers
    values.forget()  # switched on by another process a moment ago
    if reason := check_approve(approval_context(actor), operation):
        own = (reasons.SELF_APPROVAL, reasons.SELF_APPROVAL_NOBODY)
        if reason in (reasons.APPROVAL, *own):
            raise PermissionDenied(reason)
        raise OperationConflict(reason)
    revision = services.latest_revision(operation)
    if plan_revision != revision.number:
        raise OperationConflict(f"The latest plan revision is {revision.number}.")
    # an action that can be exempt got here only as production class (check_approve): the class is
    # not asked a second time, so a change in between cannot drop the code
    if ACTIONS[operation.action_type].non_production_exempt or needs_code(operation):
        check_fresh_code(actor, code)
    now = timezone.now()
    existing = operation.approvals.filter(
        plan_revision=revision, approver=actor, invalidated_at=None
    ).first()
    if existing is not None and not approval_is_valid(existing, now):
        _invalidate(actor, existing, "expired")  # frees the one-live-approval slot
        existing = None
    approval = existing or _grant(actor, operation, revision, now)
    if not outbox.signal_pending(approval):
        outbox.enqueue_approval_signal(operation, approval)  # same transaction as the approval row
    if operation.state == S.WAITING_FOR_APPROVAL:
        services.transition(operation, S.QUEUED, actor)
    return approval


def _grant(actor: User, operation: Operation, revision: PlanRevision, now: datetime) -> Approval:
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
    return approval


REVISABLE = frozenset({S.REQUESTED, S.PLANNING, S.WAITING_FOR_APPROVAL, S.QUEUED, S.REJECTED})


def check_reject(ctx: AuthorityContext, operation: Operation) -> str | None:
    """Rejecting asks what approving asks (scope, role, MFA), but only while it waits."""
    reason = check_decide(ctx, operation)
    if reason == reasons.APPROVAL or operation.state == S.WAITING_FOR_APPROVAL:
        return reason
    return _too_late(operation)


def is_requester(actor: User, operation: Operation, in_scope: bool) -> bool:
    return operation.principal_id == actor.pk and in_scope


def check_revise(actor: User, operation: Operation, in_scope: bool) -> str | None:
    """Only the requester, while still in scope, and only while the plan is not final."""
    if not is_requester(actor, operation, in_scope):
        return reasons.PLAN_PRINCIPAL
    known = operation.action_type in ACTIONS  # its module may be gone
    return None if known and operation.state in REVISABLE else reasons.REVISE_STATE


@audit.audit_denial("operation.revise_denied", "operations.operation")
@transaction.atomic
def revise_plan(actor: User, operation: Operation, arguments: Any = None) -> PlanRevision:
    """Re-validate and re-plan; store revision n+1, invalidate earlier approvals, and send a
    queued or rejected operation back to waiting_for_approval. An unchanged plan returns the
    latest revision, except from rejected, where sending it again unchanged is refused. Without
    `arguments` it plans with the stored ones, which a page may show in part only.

    Only the operation's principal may revise, and only while it is still in scope.
    """
    operation = Operation.objects.select_for_update().get(pk=operation.pk)
    visible = services.visible_operations(AuthorityContext.for_user(actor))
    in_scope = visible.filter(pk=operation.pk).exists()
    if not is_requester(actor, operation, in_scope):
        raise PermissionDenied(reasons.PLAN_PRINCIPAL)
    if reason := check_revise(actor, operation, in_scope):
        raise OperationConflict(reason)
    latest = services.latest_revision(operation)
    if arguments is None:
        arguments = latest.content["arguments"]
    arguments = ACTIONS[operation.action_type].validate(arguments)
    content = services.plan_content(operation.action_type, operation.targets, arguments, actor)
    digest = services.sha256_hex(content)
    if digest == latest.digest:
        if operation.state == S.REJECTED:
            raise OperationConflict(reasons.PLAN_UNCHANGED)
        return latest
    # whoever may not ask for this plan anew may not get it by revising
    services.require_capability(
        actor, operation.action_type, operation.targets, arguments, content["effects"]
    )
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
