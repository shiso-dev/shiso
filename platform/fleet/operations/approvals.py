"""Approvals bound to an exact plan revision.

A request (`Operation.is_request`) is answered by another person who may do it themselves; outside
production that is all it takes.

Creating an operation never approves it; `approve_operation` is a separate, explicit call, open to
a human whose live grants give `approve_prod_change` over EVERY target and every other environment
the latest plan reaches; what nobody can place takes an administrator. Whoever asked may approve it
too, unless the setting "The approver must be someone else" is on (`is_own_request`).
An approval is *stored* once and *judged* live by `approval_is_valid`, so losing the grant, MFA
or the 24 h window ends it without any hook. Only a new plan revision invalidates explicitly.
"""

import json
from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Any

from allauth.mfa.base.forms import BaseAuthenticateForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone
from rest_framework.request import Request

from base.accounts import action_reasons as reasons
from base.accounts import permission_files, permission_keys
from base.accounts.authority import AuthorityContext, covers_targets
from base.accounts.models import User
from base.accounts.read_api import display_name
from base.accounts.scoping import authority_of
from base.accounts.services import has_totp, system_actors
from base.audit import services as audit
from base.configuration import values
from base.tenancy.models import Environment
from base.view_engine import access
from fleet.operations import outbox, services
from fleet.operations.actions import (
    ACTIONS,
    Targets,
    needs_approval,
    production_class,
    reach,
    waits_for_approval,
)
from fleet.operations.models import Approval, Operation, PlanRevision, approval_lifetime

S = Operation.State
Right = Callable[..., bool]  # `may_answer`, or a page's kept answers of it
APPROVE = permission_keys.APPROVE_PROD_CHANGE
# Work that has not begun: only there does "The approver must be someone else" judge an approval.
# What was allowed to begin goes on to its end; one that stops halfway is worse.
NOT_STARTED = (S.WAITING_FOR_APPROVAL, S.QUEUED)
MUST_DIFFER = "fleet.approver_must_differ"
# who can answer what waits, in words
NOBODY_CAN = (
    "Nobody can approve this at the moment. An administrator can give somebody the permission."
)
ANY_APPROVER = "Waits for somebody who may approve for all environments it affects."
REQUEST_APPROVER = "Waits for somebody else who may control services here."
PRODUCTION_REQUEST_APPROVER = (
    "Waits for somebody else who may control services and approve production changes here."
)
NAMED_AT_MOST = 3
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


def may_answer(
    ctx: AuthorityContext,
    is_request: bool,
    action_type: str,
    targets: Targets,
    effects: list[dict[str, Any]],
    held: Callable[[str, frozenset[str]], AuthorityContext] | None = None,
) -> bool:
    """Who may say yes, by their rights alone (`ctx` is their `approval_context`). A request takes
    somebody who may do it themselves, and in production also the right to approve production."""
    if is_request:
        action = ACTIONS.get(action_type)
        if action is None or not services.holds_capability(
            ctx.user(), str(action.capability), action_type, targets, effects, held
        ):
            return False
        if not production_class(action_type, targets, effects):
            return True
    return _covers_reach(ctx, targets, effects)


def judged_once(request: Request) -> Right:
    """`may_answer` for the person reading a page: one answer for each kind of thing asked about,
    and their context of a capability kept for the request. A write that decides does not ask it."""
    found: dict[str, bool] = {}
    held = partial(authority_of, request, fresh_in_writes=True)

    def right(
        ctx: AuthorityContext,
        is_request: bool,
        action_type: str,
        targets: Targets,
        effects: list[dict[str, Any]],
    ) -> bool:
        key = json.dumps([is_request, action_type, targets, reach(effects)])
        if key not in found:
            found[key] = may_answer(ctx, is_request, action_type, targets, effects, held)
        return found[key]

    return right


def is_own_request(user_id: int | None, operation: Operation) -> bool:
    """This person asked for the operation, or owns the service account that did, and may not
    approve it: always for a request, else when the setting says so. The setting is read before
    the requester, so "off" costs nothing."""
    return _others_must_approve(operation) and user_id in requester_ids(operation)


def _others_must_approve(operation: Operation) -> bool:
    return operation.is_request or bool(values.settings_value(MUST_DIFFER))


def requester_ids(operation: Operation) -> tuple[int | None, ...]:
    return (operation.principal_id, operation.principal.service_account_owner_id)


def _people(excluded: tuple[int | None, ...]) -> models.QuerySet[User]:
    people = User.objects.filter(is_active=True, is_service_account=False)
    return people.exclude(pk__in=system_actors()).exclude(pk__in=[pk for pk in excluded if pk])


def _approvers(excluded: tuple[int | None, ...] = ()) -> list[AuthorityContext]:
    """Every person who holds the permission to approve somewhere, by role or own exception."""
    held = AuthorityContext.for_people(_people(excluded), APPROVE).values()
    return [ctx for ctx in held if ctx.holds(APPROVE, permission_files.ASSIGNED)]


def candidates(
    is_request: bool, action_type: str, excluded: tuple[int | None, ...], targets: Targets
) -> list[AuthorityContext]:
    """The approval contexts of the people who might answer; `may_answer` decides."""
    if not is_request:
        return _approvers(excluded)
    action = ACTIONS.get(action_type)
    if action is None:
        return []
    people = list(_people(excluded))
    held = AuthorityContext.for_people(people, str(action.capability))
    return [approval_context(p) for p in people if covers_targets(held[p.pk], targets)]


def few_approvers_warning() -> str:
    """Said on the setting's form; nothing is refused (decision 0173)."""
    if not values.settings_value(MUST_DIFFER):
        return ""
    pks = Environment.objects.values_list("pk", flat=True)
    everywhere = [{"type": "environment", "id": pk} for pk in pks]
    # with no environment yet, only a right over everything is a right everywhere
    count = sum(c.is_administrator or covers_targets(c, everywhere) for c in _approvers())
    return FEW_APPROVERS if count < 2 else ""


def approves_at_once(
    person: User, action_type: str, targets: Targets, effects: list[dict[str, Any]]
) -> bool:
    """This person can start such an operation and approve it themselves, with their code."""
    return (
        needs_approval(action_type, targets, effects)
        and not values.settings_value(MUST_DIFFER)
        and may_answer(approval_context(person), False, action_type, targets, effects)
    )


def waits_words(
    is_request: bool,
    action_type: str,
    targets: Targets,
    effects: list[dict[str, Any]],
    excluded: tuple[int | None, ...],
    viewer: User,
) -> str:
    """Who can answer: by name for a reader who may see these people, who is not named themselves;
    that nobody can, where nobody can; else by what they must be allowed to do."""
    found = [
        ctx.user_id
        for ctx in candidates(is_request, action_type, excluded, targets)
        if may_answer(ctx, is_request, action_type, targets, effects)
    ]
    if not found:
        return NOBODY_CAN
    if names := _names(viewer, found):
        return f"Waits for {_listed(names)}."
    if not is_request:
        return ANY_APPROVER
    production = production_class(action_type, targets, effects)
    return PRODUCTION_REQUEST_APPROVER if production else REQUEST_APPROVER


def _names(viewer: User, ids: list[int | None]) -> list[str]:
    rules, ctx = access.load(), AuthorityContext.for_user(viewer)
    if rules.refusal("accounts.User", "read", ctx):
        return []
    seen = rules.scoped("accounts.User", ctx).filter(pk__in=ids).exclude(pk=viewer.pk)
    return [display_name(user) for user in seen.order_by("first_name", "last_name", "username")]


def _listed(names: list[str]) -> str:
    if len(names) > NAMED_AT_MOST:
        return f"{', '.join(names[:NAMED_AT_MOST])} and {len(names) - NAMED_AT_MOST} more"
    return " or ".join(part for part in (", ".join(names[:-1]), names[-1]) if part)


def check_approve(
    ctx: AuthorityContext, operation: Operation, right: Right = may_answer
) -> str | None:
    if reason := check_decide(ctx, operation, right):
        return reason
    return own_request_reason(operation) if is_own_request(ctx.user_id, operation) else None


def may_approve(ctx: AuthorityContext, operation: Operation) -> bool:
    """`check_approve` without the wording of a refusal, which costs queries for an own request."""
    return check_decide(ctx, operation) is None and not is_own_request(ctx.user_id, operation)


def own_request_reason(operation: Operation) -> str:
    """Why the requester cannot approve, and whether somebody else can."""
    # shortcut: asks every approver in turn, only for the requester's own rows while the setting is
    # on; keep the answer per page if lists of own operations get slow.
    others = candidates(
        operation.is_request, operation.action_type, requester_ids(operation), operation.targets
    )
    if any(check_decide(ctx, operation) is None for ctx in others):
        return reasons.SELF_APPROVAL
    return reasons.SELF_APPROVAL_NOBODY


def _too_late(operation: Operation) -> str:
    """One that waits for its turn is "Queued" to who reads it, so it is queued here too."""
    return reasons.DECIDED_TOO_LATE[S.QUEUED if operation.waits_for_turn else operation.state]


def check_decide(
    ctx: AuthorityContext, operation: Operation, right: Right = may_answer
) -> str | None:
    """The role and the state: all that rejecting asks, and what approving asks first."""
    # the targets first: who has no right there needs no look at the plan
    if not operation.is_request and not covers_targets(ctx, operation.targets):
        return reasons.APPROVAL
    effects = services.latest_effects(operation)
    if not right(ctx, operation.is_request, operation.action_type, operation.targets, effects):
        return reasons.APPROVAL
    if operation.state not in (S.WAITING_FOR_APPROVAL, S.QUEUED):
        return _too_late(operation)
    if operation.action_type not in ACTIONS:
        return reasons.OPERATION_STATE
    # one that waits is decided also when its environment needs no approval any more
    if operation.state == S.QUEUED and not waits_for_approval(operation, effects):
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
    waits = operation.state == S.WAITING_FOR_APPROVAL or (
        operation.is_request and operation.state == S.QUEUED
    )
    return involves_production(operation) or (action.non_production_exempt and waits)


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
    operation = approval.operation
    effects = approval.plan_revision.content.get("effects", [])
    ctx = approval_context(approval.approver)
    return may_answer(ctx, operation.is_request, operation.action_type, operation.targets, effects)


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
    own = operation.approvals.filter(invalidated_at=None, approver_id__in=requester_ids(operation))
    for approval in own.select_related("plan_revision"):
        _invalidate(actor, approval, OWN_REQUEST)


def drop_own_approvals_at_start(actor: User, operation: Operation, approval_id: int) -> None:
    """Call with the operation locked, after the approval was judged. Work that starts on another
    person's approval must not have its tasks name the requester's, so that one goes while the
    setting is on. The one the work starts on always stays, also if the setting was switched on
    since it was judged."""
    if not approval_id or not _others_must_approve(operation):
        return
    if operation.approvals.get(pk=approval_id).approver_id not in requester_ids(operation):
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


def check_reject(
    ctx: AuthorityContext, operation: Operation, right: Right = may_answer
) -> str | None:
    """Rejecting asks what approving asks (scope, role, MFA), but only while it waits."""
    reason = check_decide(ctx, operation, right)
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
        actor,
        operation.action_type,
        operation.targets,
        arguments,
        content["effects"],
        may_ask=operation.is_request,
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
