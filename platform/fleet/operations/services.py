"""Creating operations (idempotent) and moving them between states.

Concurrency: two identical requests race on the database unique constraint
(principal, action type, idempotency key). The loser's INSERT waits for the winner to commit,
fails inside a savepoint, and then reads the winner's row, so exactly one operation exists.
"""

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, models, transaction
from django.utils import timezone

from base.accounts import permission_files
from base.accounts.authority import (
    TARGET_MODELS,
    AuthorityContext,
    covers_targets,
    has_capability,
)
from base.accounts.models import User
from base.accounts.scoping import Conflict
from base.accounts.services import is_system_actor
from base.audit import services as audit
from base.configuration.values import settings_value
from base.tenancy.models import Client
from fleet.operations import outbox
from fleet.operations.actions import (
    ACTIONS,
    Action,
    involves_production_targets,
    production_class,
    waits_for_approval,
)
from fleet.operations.models import Operation, OperationTarget, PlanRevision
from fleet.operations.models.operation import REASON_LENGTH
from fleet.permission_keys import DISCOVER_HOSTS, SERVER_WIDE

TARGET_TYPES = (*TARGET_MODELS, "host")
MAX_KEY_LENGTH = 200
# not in a reason: control characters except line breaks, characters that turn the direction of
# writing, break a line unseen or are unseen themselves, and lone surrogates, which PostgreSQL
# does not take
MISLEADING = re.compile(
    "[\x00-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b\u2028\u2029\ufeff\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)


class IdempotencyConflict(Exception):
    """The idempotency key was used before with a different request."""


class AnswerChanged(Exception):
    """What the caller was told they may do (`as_request`) no longer holds."""

    def __init__(self) -> None:
        super().__init__("What you may do here has changed. Open the window again.")


def under_way_words(action_type: str, how: str) -> str:
    return f"A {action_type.rpartition('.')[2]} is {how}."


class AlreadyWaiting(Exception):
    """The same person has this request waiting for an approval already."""

    def __init__(self, action_type: str) -> None:
        super().__init__(under_way_words(action_type, "waiting for approval"))


def _unknown_target() -> ValidationError:
    return ValidationError({"targets": ["Unknown target."]})  # same for missing and hidden


S = Operation.State
TERMINAL = frozenset({S.SUCCEEDED, S.FAILED, S.CANCELED})
CLIENT_TAKEN = (
    "SHISO is running as many checks for this client as it can at one time. Wait until one of "
    "them has ended, then try again."
)
ALL_TAKEN = (
    "SHISO is running as many checks for all projects together as it can at one time. Wait a "
    "moment, then try again."
)
RUNNING_STATES = frozenset({S.RUNNING, S.VERIFYING, S.CANCELING})  # its job may be running
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    S.REQUESTED: frozenset({S.PLANNING, S.FAILED, S.CANCELED}),
    S.PLANNING: frozenset({S.WAITING_FOR_APPROVAL, S.QUEUED, S.FAILED, S.CANCELED}),
    S.WAITING_FOR_APPROVAL: frozenset({S.PLANNING, S.QUEUED, S.REJECTED, S.FAILED, S.CANCELED}),
    S.REJECTED: frozenset({S.WAITING_FOR_APPROVAL, S.CANCELED}),
    S.QUEUED: frozenset({S.RUNNING, S.WAITING_FOR_APPROVAL, S.FAILED, S.CANCELED}),
    S.RUNNING: frozenset({S.VERIFYING, S.CANCELING, S.FAILED, S.NEEDS_ATTENTION}),
    # the end of the job decides: it may be done before it reads the request
    S.CANCELING: frozenset({S.VERIFYING, S.CANCELED, S.FAILED, S.NEEDS_ATTENTION}),
    S.VERIFYING: frozenset({S.SUCCEEDED, S.FAILED, S.NEEDS_ATTENTION}),
    S.NEEDS_ATTENTION: frozenset(
        {S.RUNNING, S.VERIFYING, S.WAITING_FOR_APPROVAL, S.QUEUED, S.FAILED, S.CANCELED}
    ),
    **{terminal: frozenset[str]() for terminal in TERMINAL},
}


def sha256_hex(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def canonical_targets(raw: Any) -> list[dict[str, Any]]:
    """Validate the shape; return the targets sorted and deduplicated."""
    limit = int(settings_value("fleet.max_targets_per_operation"))
    if not isinstance(raw, list) or not 1 <= len(raw) <= limit:
        raise ValidationError({"targets": [f"Expected 1 to {limit} targets."]})
    for t in raw:
        if (
            not isinstance(t, dict)
            or set(t) != {"type", "id"}
            or t["type"] not in TARGET_TYPES
            or type(t["id"]) is not int
            or not 0 < t["id"] < 2**63  # bigint range: larger ids would reach the database as a 500
        ):
            raise ValidationError({"targets": ['Each target is {"type", "id"}.']})
    return [{"type": kind, "id": pk} for kind, pk in sorted({(t["type"], t["id"]) for t in raw})]


def _resolve_targets(ctx: AuthorityContext, targets: list[dict[str, Any]]) -> list[OperationTarget]:
    """Unsaved rows for targets the caller's live scope covers; anything else is "unknown"."""
    covered = {
        "client": ctx.granted_client_ids,
        "project": ctx.granted_project_ids,
        "environment": ctx.environment_ids,
    }
    rows: list[OperationTarget] = []
    host_ids = [t["id"] for t in targets if t["type"] == "host"]
    if host_ids:  # installation-wide: the discover_hosts capability, not a client scope (0049)
        found_hosts = set(
            apps.get_model("agents", "Host")
            .objects.filter(id__in=host_ids)
            .values_list("id", flat=True)
        )
        if not ctx.holds(DISCOVER_HOSTS, "all") or found_hosts != set(host_ids):
            raise _unknown_target()
        rows += [OperationTarget(client=None, target_host_id=i) for i in host_ids]
    for kind, model in TARGET_MODELS.items():
        ids = [t["id"] for t in targets if t["type"] == kind]
        if not ids:
            continue
        if not ctx.everywhere and not set(ids) <= covered[kind]:
            raise _unknown_target()
        owner = "id" if kind == "client" else "client_id"
        found = dict(model.objects.filter(id__in=ids).values_list("id", owner))
        if set(found) != set(ids):
            raise _unknown_target()
        rows += [OperationTarget(client_id=found[i], **{f"target_{kind}_id": i}) for i in ids]
    return rows


def _validated_request(
    action_type: Any, action_version: Any, arguments: Any
) -> tuple[str, int, dict[str, Any]]:
    action = ACTIONS.get(action_type) if isinstance(action_type, str) else None
    if action is None:
        raise ValidationError({"action_type": ["Unknown action type."]})
    if type(action_version) is not int or action_version != action.version:
        raise ValidationError({"action_version": [f"Unsupported version; use {action.version}."]})
    return action_type, action_version, action.validate(arguments)


def _extras(action_type: str, reason: Any, as_request: Any) -> dict[str, Any]:
    """The optional parts of a create body, checked; only what says something is kept, so a body
    without them hashes as it always did."""
    if as_request is not None and type(as_request) is not bool:
        raise ValidationError({"as_request": ["Expected true or false."]})
    found = {} if as_request is None else {"as_request": as_request}
    if isinstance(reason, str):
        reason = reason.strip()
    if reason is None or reason == "":
        return found
    if not ACTIONS[action_type].can_be_requested:
        raise ValidationError({"reason": ["This action takes no reason."]})
    if not isinstance(reason, str) or len(reason) > REASON_LENGTH:
        raise ValidationError({"reason": [f"Write at most {REASON_LENGTH} characters of text."]})
    if MISLEADING.search(reason):
        why = "Write plain text, without control characters or characters that turn its direction."
        raise ValidationError({"reason": [why]})
    return {**found, "reason": reason}


def canonical_request(data: Any) -> Any:
    """What makes two create bodies the same request (target order and duplicates do not count)."""
    if not isinstance(data, dict):
        return data
    action_type, action_version, arguments = _validated_request(
        data.get("action_type"), data.get("action_version"), data.get("arguments")
    )
    return {
        "action_type": action_type,
        "action_version": action_version,
        "targets": canonical_targets(data.get("targets")),
        "arguments": arguments,
        **_extras(action_type, data.get("reason"), data.get("as_request")),
    }


def latest_revision(operation: Operation) -> PlanRevision:
    return operation.plan_revisions.order_by("-number").first()  # type: ignore[return-value]


def latest_effects(operation: Operation) -> list[dict[str, Any]]:
    """The effects of the newest plan version. A list of operations prefetches the newest one,
    so asking this of each row costs no query."""
    revisions = operation.plan_revisions.all()
    latest = max(revisions, key=lambda revision: revision.number, default=None)
    return latest.content.get("effects", []) if latest else []


def plan_content(
    action_type: str, targets: list[dict[str, Any]], arguments: Any, viewer: User
) -> dict[str, Any]:
    """The immutable content of a plan revision; `arguments` must already be validated. A refusal is
    worded for `viewer`; the content depends on them only where who asks is part of the plan."""
    return {
        "targets": targets,
        "arguments": arguments,
        "effects": ACTIONS[action_type].plan(targets, arguments, viewer),
    }


def _settle_request(
    operation: Operation, principal: User, content: dict[str, Any], as_request: bool | None
) -> None:
    """Asked again, now that the plan says whom it reaches; a refusal rolls everything back."""
    operation.is_request = require_capability(
        principal,
        operation.action_type,
        content["targets"],
        content["arguments"],
        content["effects"],
        may_ask=True,
    )
    if as_request is not None and as_request != operation.is_request:
        raise AnswerChanged
    if operation.is_request:
        _refuse_a_second(operation, principal)
        operation.save(update_fields=["is_request"])


def _refuse_a_second(operation: Operation, principal: User) -> None:
    """The grey button's rule, asked on the server too. The lock holds back another post of the
    same person until this one is committed."""
    User.objects.select_for_update(no_key=True).get(pk=principal.pk)
    waiting = Operation.objects.filter(
        principal=principal,
        action_type=operation.action_type,
        targets=operation.targets,
        is_request=True,
        state=S.WAITING_FOR_APPROVAL,
    )
    if waiting.exists():
        raise AlreadyWaiting(operation.action_type)


@audit.audit_denial("operation.create_denied", "operations.operation")
@transaction.atomic
def create_operation(
    principal: User,
    *,
    action_type: Any,
    action_version: Any,
    targets: Any,
    arguments: Any,
    idempotency_key: str,
    reason: Any = None,
    as_request: Any = None,
) -> tuple[Operation, bool]:
    """Return (operation, created). A replay of the same request returns the first operation.

    Raises ValidationError (400) for a bad request or a target outside the caller's live scope,
    and IdempotencyConflict (409) when the key was used with a different request. A person who
    may only ask for the action makes a request (`is_request`); AnswerChanged (409) when
    `as_request` says otherwise.
    """
    if not idempotency_key.strip() or len(idempotency_key) > MAX_KEY_LENGTH:
        raise ValidationError({"idempotency_key": [f"1 to {MAX_KEY_LENGTH} characters."]})
    action_type, action_version, arguments = _validated_request(
        action_type, action_version, arguments
    )
    canonical = canonical_targets(targets)
    action = ACTIONS[action_type]
    wrong = {t["type"] for t in canonical} - action.target_types
    if wrong or ("host" in action.target_types and len(canonical) != 1):
        raise ValidationError(
            {"targets": [f"{action_type} takes {sorted(action.target_types)} targets."]}
        )
    extras = _extras(action_type, reason, as_request)
    reason, as_request = extras.get("reason", ""), extras.get("as_request")
    rows = _resolve_targets(AuthorityContext.for_user(principal), canonical)
    require_capability(principal, action_type, canonical, arguments, may_ask=True)
    request_hash = sha256_hex(
        {
            "action_type": action_type,
            "action_version": action_version,
            "targets": canonical,
            "arguments": arguments,
            **({"reason": reason} if reason else {}),
        }
    )
    try:
        with transaction.atomic():  # savepoint: a unique violation must not poison the outer one
            operation = Operation.objects.create(
                principal=principal,
                action_type=action_type,
                action_version=action_version,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                targets=canonical,
                reason=reason,
            )
    except IntegrityError:
        existing = Operation.objects.filter(
            principal=principal, action_type=action_type, idempotency_key=idempotency_key
        ).first()
        if existing is None:  # some other integrity failure, not the idempotency race
            raise
        if existing.request_hash != request_hash:
            raise IdempotencyConflict from None
        return existing, False
    for row in rows:
        row.operation = operation
    OperationTarget.objects.bulk_create(rows)
    content = plan_content(action_type, canonical, arguments, principal)
    _settle_request(operation, principal, content, as_request)
    waiting = waits_for_approval(operation, content["effects"])
    PlanRevision.objects.create(
        operation=operation, number=1, content=content, digest=sha256_hex(content)
    )
    audit.record(
        principal,
        "operation.created",
        operation,
        client=audit_client(operation),
        detail={
            "action_type": action_type,
            "action_version": action_version,
            "target_count": len(canonical),
            **({} if waiting else {"approval": _no_approval(action)}),
            **({"request": True} if operation.is_request else {}),
            **_controlled(action_type, rows, content["effects"]),
        },
    )
    operation = transition(operation, S.PLANNING, principal)
    if waiting:  # then waits for the explicit approve call (P13)
        operation = transition(operation, S.WAITING_FOR_APPROVAL, principal)
    else:  # read-only (0041) or non-production service control (0170): nothing to wait for
        operation = transition(operation, S.QUEUED, principal)
    outbox.enqueue_start(operation)  # same transaction: no operation without its start event
    # no approval will come: tell the workflow that waits for one to go ahead
    if not waiting and (action.requires_approval or action.runs_plan):
        outbox.enqueue_approval_signal(operation, None)
    return operation, True


# Who may run a capability-gated action: production needs the capability over every target at
# "all" or "assigned"; a purely non-production target set also takes "assigned_nonprod". A person
# at "request" cannot run it themselves (403). The mixed-target rule of `needs_approval` applies.
PRODUCTION_LEVELS = frozenset({"all", "assigned"})
NON_PRODUCTION_LEVELS = frozenset({"all", "assigned", "assigned_nonprod"})


def hold_place(
    kinds: Sequence[str],
    where: dict[str, Any],
    most: int,
    too_many: str,
    client: Any,
    per_client: int,
) -> None:
    """Refuses when the new operation, which the caller's transaction holds already, is one more
    than there is room for: `most` of `kinds` on `where`, and of all actions that hold a place of
    the main worker `per_client` for this client and half of the places for everybody."""
    with connection.cursor() as cursor:  # so two requests cannot both take the last place
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('operations.places'))")
    open_ = Operation.objects.exclude(state__in=(*TERMINAL, S.NEEDS_ATTENTION))
    if open_.filter(action_type__in=kinds, **where).count() > most:
        raise Conflict(too_many)
    holding = [key for key, action in ACTIONS.items() if action.holds_place]
    started = open_.filter(action_type__in=holding)
    # Half of the main worker stays free for everything else that people start.
    places = max(1, settings.SHISO_WORKER_ACTIVITY_SLOTS // 2)
    if started.count() > places:
        raise Conflict(ALL_TAKEN)
    # On a small worker too, one client leaves a place for the others.
    if started.filter(target_rows__client__in=client).count() > max(1, min(per_client, places - 1)):
        raise Conflict(CLIENT_TAKEN)


def holds_capability(
    person: User,
    capability: str,
    action_type: str,
    targets: list[dict[str, Any]],
    effects: Sequence[dict[str, Any]] = (),
    held: Callable[[str, frozenset[str]], AuthorityContext] | None = None,
) -> bool:
    """`held`: the person's context of a capability at these levels, kept by a page that asks
    often."""
    if capability in SERVER_WIDE and {t["type"] for t in targets} == {"host"}:
        # a server belongs to no client, so no grant "covers" it: the permission itself decides
        if person.is_service_account:
            return False
        return AuthorityContext.for_user(person).holds(capability, "all")
    action = ACTIONS[action_type]
    production = production_class(action_type, targets, effects)
    levels = PRODUCTION_LEVELS if production else NON_PRODUCTION_LEVELS
    if action.request_is_enough:
        levels |= {permission_files.REQUEST}
    if production and action.production_capability:
        capability = action.production_capability
    if held is None:
        return has_capability(person, capability, targets, levels)
    return not person.is_service_account and covers_targets(held(capability, levels), targets)


def may_request(person: User, action_type: str, targets: list[dict[str, Any]]) -> bool:
    """May ask for it: holds the capability at any level over environments they may see. A server
    is never asked for, and a service account asks for nothing."""
    action = ACTIONS[action_type]
    if not action.can_be_requested or any(t["type"] != "environment" for t in targets):
        return False
    any_level: frozenset[str] = frozenset()  # any but none
    return has_capability(person, str(action.capability), targets, any_level)


def could_request(person: User, operation: Operation) -> bool:
    """Whether this person could ask for this operation there now: every target within their
    access, and the permission its action needs."""
    ctx = AuthorityContext.for_user(person)
    if not ctx.is_administrator:  # who may also clear what a deleted target left behind
        try:
            _resolve_targets(ctx, operation.targets)
        except ValidationError:
            return False
    action = ACTIONS.get(operation.action_type)
    if action is None:  # its module is gone: nobody can ask for it
        return ctx.is_administrator
    if action.capability is None:
        return True
    return holds_capability(
        person,
        action.capability,
        operation.action_type,
        operation.targets,
        latest_effects(operation),
    )


def require_capability(
    principal: User,
    action_type: str,
    targets: list[dict[str, Any]],
    arguments: dict[str, Any],
    effects: Sequence[dict[str, Any]] = (),
    *,
    may_ask: bool = False,
) -> bool:
    """The person may run this action on these targets now; with `may_ask`, or may only ask for it,
    which is what True says. Asked when an operation is created or revised and, when no approver
    answers for it, again before each of its steps (there without `may_ask`)."""
    action = ACTIONS[action_type]
    # the system actor holds no grant and is an administrator for what SHISO itself starts (0170)
    if action.capability is None or is_system_actor(principal):
        return False
    if holds_capability(principal, action.capability, action_type, targets, effects):
        return False
    if may_ask and may_request(principal, action_type, targets):
        return True
    if not involves_production_targets(targets) and has_capability(
        principal, action.capability, targets, NON_PRODUCTION_LEVELS
    ):  # what is missing is not a permission: the plan says what is wrong with the service
        action.plan(targets, arguments, principal)
    raise PermissionDenied(action.refusal)


def _no_approval(action: Action) -> str:
    never = action.runs_plan and not action.requires_approval
    return "approval not required" + ("" if never else ": non-production")


def service_names(effects: list[dict[str, Any]], words: dict[str, str] | None = None) -> str:
    """The planned services for the audit, which outlives the operation: "<server>: <name>", with
    what became of each step when `words` says it (by step id)."""
    hosts = apps.get_model("agents", "Host").objects.in_bulk({e["host_id"] for e in effects})
    names = [f"{hosts[e['host_id']].name}: {e['resource'].partition('.')[2]}" for e in effects]
    if words is None:
        return ", ".join(names)
    return ", ".join(
        f"{name} ({words.get(e['step_id'], 'not run')})"
        for name, e in zip(names, effects, strict=True)
    )


def _controlled(
    action_type: str, rows: list[OperationTarget], effects: list[dict[str, Any]]
) -> dict[str, str]:
    if not action_type.startswith("core.service."):
        return {}
    row = rows[0]  # a service action has exactly one target
    kind = "environment" if row.target_environment else "server"
    name = getattr(row.target_environment or row.target_host, "name", "")
    return {"targets": f"{kind} {name}", "services": service_names(effects)}


def audit_client(operation: Operation) -> Client | None:
    """The one client all targets belong to, or None for a cross-client operation."""
    owners = set(
        OperationTarget.objects.filter(operation=operation).values_list("client_id", flat=True)
    )
    return Client(pk=owners.pop()) if len(owners) == 1 and None not in owners else None


@transaction.atomic
def transition(operation: Operation, to_state: str, actor: User | None = None) -> Operation:
    """Move to `to_state` along an allowed edge, under a row lock; terminal states are final.
    `actor` is the person who asked; None is the system (a workflow activity)."""
    locked = Operation.objects.select_for_update().get(pk=operation.pk)
    if to_state not in ALLOWED_TRANSITIONS[locked.state]:
        raise ValidationError(f"An operation cannot go from {locked.state} to {to_state}.")
    was, locked.state = locked.state, to_state
    if to_state in (S.QUEUED, S.WAITING_FOR_APPROVAL, S.RUNNING):  # a new run can fail again
        locked.dealt_with_at = locked.dealt_with_by = None
        locked.dealt_with_note = ""
    if to_state in (S.QUEUED, S.WAITING_FOR_APPROVAL):  # a new run: forget the old one
        locked.started_at = locked.finished_at = None
    elif to_state == S.RUNNING:
        locked.started_at, locked.finished_at = timezone.now(), None
    elif to_state in TERMINAL and was in RUNNING_STATES:  # later, nobody knows when it ended
        locked.finished_at = timezone.now()
    locked.save(
        update_fields=[
            "state",
            "started_at",
            "finished_at",
            "updated_at",
            "dealt_with_at",
            "dealt_with_by",
            "dealt_with_note",
        ]
    )
    return locked


def job_waits(operation: Operation) -> None:
    """Running, but another job has the turn on its server: its clock has not started. Call with
    the operation locked, as `job_runs`."""
    if operation.started_at is not None:
        operation.started_at = None
        operation.save(update_fields=["started_at"])


def job_runs(operation: Operation) -> None:
    """It has its turn: the clock starts, once."""
    if operation.started_at is None:
        operation.started_at = timezone.now()
        operation.save(update_fields=["started_at"])


def visible_operations(ctx: AuthorityContext) -> models.QuerySet[Operation]:
    """The operations the record rules show, newest first."""
    from base.view_engine import access

    return access.load().scoped("operations.Operation", ctx).order_by("-created_at", "-id")
