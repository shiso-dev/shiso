"""Adoption: an operator turns a candidate into a resource the platform observes (decision 0056).

Nothing here runs on a scan: a scan never accepts, rejects or reassigns anything. Who may act is
decided by `adopt_inventory` (decision 0049): the Administrator role with every environment, a
role at `assigned` with the environments of its own grants only. The environment of a database
is chosen from `visible_environments(ctx)`, a scoped queryset, so an environment outside the
caller's grants is refused exactly like one that does not exist (closes P09 for this path).
Everything else (runtimes, filestores, routes, servers) is host-level and only an administrator
adopts it. Every change is audited with its before and after; no value in them can be a secret
(only ids, states, names, and the version or edition an operator typed).
"""

import json
import re
from collections.abc import Iterable
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet
from django.http import Http404
from django.utils import timezone

from base.accounts import action_reasons as reasons
from base.accounts.authority import CAPABILITY_LEVELS, AuthorityContext, visible_environments
from base.audit import services as audit
from base.audit.redaction import scrub_secrets
from base.tenancy.models import Client, Environment
from base.tracking import track
from discovery import permission_keys, visibility
from discovery.derive import dependents, rederive_servers
from discovery.models import DriftProposal, Relation, Resource
from discovery.models.relation import HAS_SERVED
from discovery.models.resource import LOST, UNCONFIRMED

S = Resource.State
VERSION = re.compile(r"\d{1,2}\.\d{1,2}", re.ASCII)
EDITIONS = ("community", "enterprise")
# action -> (states it may start from, state after or None, audit action)
RULES: dict[str, tuple[frozenset[str], str | None, str]] = {
    "accept": (frozenset({S.CANDIDATE, S.REJECTED}), S.ADOPTED, "discovery.resource_accepted"),
    "edit": (frozenset({S.CANDIDATE, S.ADOPTED}), None, "discovery.resource_edited"),
    "reject": (frozenset({S.CANDIDATE}), S.REJECTED, "discovery.resource_rejected"),
    "unadopt": (frozenset({S.ADOPTED}), S.CANDIDATE, "discovery.resource_unadopted"),
}


class Conflict(Exception):
    """The resource or proposal is not in a state that allows the change (HTTP 409)."""


def adopt_context(user: object) -> AuthorityContext:
    return AuthorityContext.for_user(user, permission_keys.ADOPT_INVENTORY, CAPABILITY_LEVELS)


def may_adopt(ctx: AuthorityContext) -> bool:
    return ctx.is_administrator or bool(ctx.client_ids)  # a live grant of a capable role


def with_action_visibility(qs: QuerySet[Resource], ctx: AuthorityContext) -> QuerySet[Resource]:
    return qs.annotate(
        adoption_visible=Exists(visibility.visible_resources(ctx).filter(pk=OuterRef("pk")))
    )


def _resource_permission(ctx: AuthorityContext, resource: Resource) -> str | None:
    if not may_adopt(ctx):
        return reasons.ADOPTION
    if resource.kind != Resource.Kind.DATABASE and not ctx.is_administrator:
        return reasons.HOST_RESOURCE
    visible = getattr(resource, "adoption_visible", None)
    if visible is None:
        visible = visibility.visible_resources(ctx).filter(pk=resource.pk).exists()
    return None if visible else reasons.OUTSIDE_SCOPE


def _check_resource(ctx: AuthorityContext, resource: Resource, verb: str) -> str | None:
    if reason := _resource_permission(ctx, resource):
        return reason
    return None if resource.state in RULES[verb][0] else reasons.RESOURCE_STATE


def check_adopt(ctx: AuthorityContext, resource: Resource) -> str | None:
    return _check_resource(ctx, resource, "accept")


def check_edit(ctx: AuthorityContext, resource: Resource) -> str | None:
    return _check_resource(ctx, resource, "edit")


def check_reject(ctx: AuthorityContext, resource: Resource) -> str | None:
    return _check_resource(ctx, resource, "reject")


def check_unadopt(ctx: AuthorityContext, resource: Resource) -> str | None:
    return _check_resource(ctx, resource, "unadopt")


def _check_proposal(ctx: AuthorityContext, proposal: DriftProposal, accept: bool) -> str | None:
    if reason := _resource_permission(ctx, proposal.resource):
        return reason
    if proposal.state != DriftProposal.State.OPEN or proposal.resource.state != S.ADOPTED:
        return reasons.PROPOSAL_STATE
    if accept and any(
        key != "present" and proposal.resource.attributes.get(key) != change["from"]
        for key, change in proposal.changes.items()
    ):
        return reasons.PROPOSAL_STALE
    return None


def check_accept_proposal(ctx: AuthorityContext, proposal: DriftProposal) -> str | None:
    return _check_proposal(ctx, proposal, True)


def check_reject_proposal(ctx: AuthorityContext, proposal: DriftProposal) -> str | None:
    return _check_proposal(ctx, proposal, False)


def _refuse(reason: str) -> None:
    if reason in {reasons.ADOPTION, reasons.HOST_RESOURCE, reasons.OUTSIDE_SCOPE}:
        raise PermissionDenied(reason)
    raise Conflict(reason)


def _json(value: Any) -> str:
    return scrub_secrets(json.dumps(value, sort_keys=True))[:2000]


def chosen_environment(ctx: AuthorityContext, value: Any) -> Environment:
    """The environment among the caller's own; unknown and forbidden look the same."""
    env = None
    if type(value) is int:
        env = visible_environments(ctx).filter(pk=value).select_related("client").first()
    if env is None:
        raise ValidationError({"environment": ["Unknown environment."]})
    return env


def _corrections(resource: Resource, value: Any) -> dict[str, str]:
    """The operator's version and edition for a runtime; null removes one."""
    ok = isinstance(value, dict) and set(value) <= {"version", "edition"}
    if not ok or resource.kind != Resource.Kind.RUNTIME:
        raise ValidationError({"corrections": ["Only a runtime takes {version, edition}."]})
    merged = {**resource.corrections, **value}
    if not (merged.get("version") is None or VERSION.fullmatch(str(merged["version"]))):
        raise ValidationError({"corrections": ["version looks like 18.0."]})
    if merged.get("edition") not in (None, *EDITIONS):
        raise ValidationError({"corrections": [f"edition is one of {', '.join(EDITIONS)}."]})
    return {k: v for k, v in merged.items() if v is not None}


def lock_rows(ctx: AuthorityContext, pks: Iterable[int]) -> None:
    """Every row that changing these may write, locked in the order in which a scan locks its rows
    (by pk): the two wait for each other and never both at once."""
    pks = list(visibility.visible_resources(ctx).filter(pk__in=pks).values_list("pk", flat=True))
    rows = Resource.objects.select_for_update().filter(Q(pk__in=pks) | dependents(pks))
    list(rows.order_by("pk").values_list("pk"))


def _lock_resource(ctx: AuthorityContext, pk: int) -> Resource:
    resource = visibility.visible_resources(ctx).select_for_update(of=("self",)).filter(pk=pk)
    found = resource.first()
    if found is None:
        raise Http404  # outside the caller's scope looks like a missing resource
    return found


def _client_id(*environment_ids: int | None) -> int | None:
    for pk in environment_ids:
        if pk is not None:
            return Environment.objects.filter(pk=pk).values_list("client_id", flat=True).first()
    return None


def _check_data(action: str, data: Any) -> None:
    takes_data = action in ("accept", "edit")
    if (
        not isinstance(data, dict)
        or (data and not takes_data)
        or not set(data) <= {"environment", "corrections"}
    ):
        raise ValidationError({"detail": ["Expected an object with environment and corrections."]})


def _snapshot(resource: Resource) -> dict[str, Any]:
    return {
        "state": str(resource.state),
        "environment": resource.environment_id,
        "corrections": resource.corrections,
    }


def _assign(
    ctx: AuthorityContext, resource: Resource, action: str, new_state: Any, data: dict[str, Any]
) -> None:
    """Put the environment, corrections and state of the change on the resource (not saved)."""
    if "environment" in data and data["environment"] is not None:
        if resource.kind != Resource.Kind.DATABASE:
            raise ValidationError({"environment": ["Only a database is assigned to one."]})
        resource.environment = chosen_environment(ctx, data["environment"])
    elif "environment" in data or action == "unadopt":
        resource.environment = None
    if "corrections" in data:
        resource.corrections = _corrections(resource, data["corrections"])
    if new_state:
        resource.state = new_state
    if resource.kind == Resource.Kind.DATABASE and resource.state == S.ADOPTED:
        if resource.environment_id is None:
            raise ValidationError({"environment": ["A database is adopted into an environment."]})


def _change_detail(
    resource: Resource, before: dict[str, Any], after: dict[str, Any]
) -> dict[str, Any]:
    detail: dict[str, Any] = {"kind": resource.kind, "name": resource.name}
    for key in before:
        value = (
            (_json(before[key]), _json(after[key]))
            if key == "corrections"
            else (before[key], after[key])
        )
        detail[f"{key}_before"], detail[f"{key}_after"] = value
    return detail


def _leave(links: QuerySet[Relation]) -> None:
    """The services no longer have these databases. That they had them stays known."""
    for link in links:
        Relation.objects.update_or_create(
            kind=Relation.Kind.SERVED, source_id=link.source_id, target_id=link.target_id,
            defaults={"basis": "former", "last_scan_id": link.last_scan_id},
        )  # fmt: skip
        link.delete()


def _confirm_services(ctx: AuthorityContext, database: Resource, before: int | None) -> None:
    """Whose are the services that use this database? An administrator who assigns it says that:
    the ones the last scans found on it are its environment's. One that is gone no longer counts
    once another uses it, and does not move along to another environment; that it was there stays
    known, for its name can come back as another client's. A client's own people
    cannot say it: the service on it may be another client's, so what they take from "nobody's"
    or move to another environment waits for an administrator. What a service wrote before that
    moment can be another client's, unless this is the first time that anybody gets it."""
    serving = Relation.objects.filter(kind=Relation.Kind.SERVES, target=database)
    bases = dict(serving.values_list("pk", "basis"))
    if ctx.is_administrator or before != database.environment_id:
        serving.update(basis=UNCONFIRMED)
    if not ctx.is_administrator:
        return
    now = serving.filter(last_scan=F("source__last_scan"))
    lost = Resource.objects.filter(LOST, kind=Resource.Kind.RUNTIME)
    if now.exclude(source__in=lost).exists():
        _leave(serving.filter(source__in=lost))
    elif before != database.environment_id:
        now = now.exclude(source__in=lost)
    for link in now.select_related("source"):
        links = link.source.relations_out
        serves = links.filter(kind=Relation.Kind.SERVES)
        _leave(serves.exclude(last_scan=link.source.last_scan_id))
        # a service found before any database of it was: nobody knows whose it was until then
        known = serves.filter(target__first_scan=link.source.first_scan_id).exists()
        left = not known or links.filter(kind=Relation.Kind.SERVED).exists()
        first = bases[link.pk] == "database_candidates" and before is None and not left
        same = bases[link.pk] == "administrator" and before == database.environment_id
        if not first and not same:
            link.since = timezone.now()
        link.basis = "administrator"
        link.save(update_fields=["basis", "since"])


@transaction.atomic
def change_resource(actor: Any, pk: int, action: str, data: Any) -> Resource:
    """accept | edit | reject | unadopt a resource. Raises Http404, PermissionDenied,
    ValidationError (400) or Conflict (409)."""
    ctx = adopt_context(actor)
    if not may_adopt(ctx):
        raise PermissionDenied(reasons.ADOPTION)
    lock_rows(ctx, [pk])
    resource = _lock_resource(ctx, pk)
    check = {
        "accept": check_adopt,
        "edit": check_edit,
        "reject": check_reject,
        "unadopt": check_unadopt,
    }[action]
    if reason := check(ctx, resource):
        _refuse(reason)
    _, new_state, audit_action = RULES[action]
    _check_data(action, data)
    before = _snapshot(resource)
    _assign(ctx, resource, action, new_state, data)
    resource.save(update_fields=["state", "environment", "corrections"])
    track(resource, actor)
    if action == "accept" and resource.status.get("away"):
        resource.doubt_databases()  # once it is adopted, the next scan no longer does
    if action == "unadopt":
        resource.proposals.filter(state=DriftProposal.State.OPEN).delete()  # moot once released
        if resource.kind == Resource.Kind.RUNTIME:
            resource.doubt_databases()
            resource.status = {**resource.status, "released": True}  # until the next scan
            resource.save(update_fields=["status"])
    if resource.kind == Resource.Kind.DATABASE:
        if before["environment"] not in (None, resource.environment_id):
            services = Resource.objects.filter(
                relations_out__kind__in=HAS_SERVED, relations_out__target=resource
            )
            service: Any  # its thread in `extensions` adds the method
            for service in services.distinct():
                service.database_moved(before["environment"], resource.environment_id, actor)
        if data.get("environment") is not None:
            _confirm_services(ctx, resource, before["environment"])
        rederive_servers(resource)
    after = _snapshot(resource)
    client_id = _client_id(after["environment"], before["environment"])
    audit.record(
        actor,
        audit_action,
        resource,
        detail=_change_detail(resource, before, after),
        client=Client(pk=client_id) if client_id else None,
    )
    return resource


def _apply(resource: Resource, changes: dict[str, Any]) -> None:
    attributes = dict(resource.attributes)
    for key, change in changes.items():
        if key == "present":  # an adopted resource that vanished: the operator confirms it
            if not change["to"]:
                resource.state = S.GONE
        elif change["to"] is None:
            attributes.pop(key)
        else:
            attributes[key] = change["to"]
    resource.attributes = attributes


@transaction.atomic
def resolve_proposal(actor: Any, pk: int, accept: bool) -> DriftProposal:
    """Accept (the adopted resource takes the new values) or reject (nothing changes) a proposal."""
    ctx = adopt_context(actor)
    if not may_adopt(ctx):
        raise PermissionDenied(reasons.ADOPTION)
    proposal = (
        DriftProposal.objects.select_for_update(of=("self",))
        .filter(pk=pk, resource__in=visibility.visible_resources(ctx).values("id"))
        .first()
    )
    if proposal is None:
        raise Http404
    resource = _lock_resource(ctx, proposal.resource_id)
    proposal.resource = resource
    check = check_accept_proposal if accept else check_reject_proposal
    if reason := check(ctx, proposal):
        _refuse(reason)
    if accept:
        _apply(resource, proposal.changes)
        resource.save(update_fields=["attributes", "state"])
        track(resource, actor)
    proposal.state = DriftProposal.State.ACCEPTED if accept else DriftProposal.State.REJECTED
    proposal.resolved_at = timezone.now()
    proposal.save(update_fields=["state", "resolved_at"])
    client_id = _client_id(resource.environment_id)
    audit.record(
        actor, f"discovery.proposal_{proposal.state}", proposal,
        client=Client(pk=client_id) if client_id else None,
        detail={"resource_id": resource.pk, "kind": resource.kind, "name": resource.name,
                "changes": _json(proposal.changes), "resource_state_after": str(resource.state)},
    )  # fmt: skip
    return proposal
