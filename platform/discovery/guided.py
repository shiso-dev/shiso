"""Guided adoption (decision 0127): found items go into one environment, previewed or for real.

Preview and adopt are the same function, `run`: it creates the project and environment when the
person asked for new ones, accepts every resource through `adoption.change_resource` (so the
rules, the audit events and the re-derivation are the ones of a single adoption) and reads the
runtimes and PostgreSQL servers that the assignment touches. A preview then rolls the whole
transaction back and an adoption commits it, so the preview shows exactly what adopting does
and a failure on any resource leaves nothing adopted.
"""

from typing import Any, cast

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts import action_reasons as reasons
from base.accounts import permission_keys
from base.accounts.authority import CAPABILITY_LEVELS, AuthorityContext, visible_clients
from base.accounts.list_permissions import may_use_list
from base.accounts.scoping import authority_of
from base.tenancy.api import (
    EnvironmentSerializer,
    EnvironmentViewSet,
    ProjectSerializer,
    ProjectViewSet,
)
from base.tenancy.models import Environment
from base.view_engine.model_api import save_audited
from discovery import adoption, visibility, workspace
from discovery.models import Relation, Resource
from discovery.permission_keys import ADOPT_INVENTORY
from fleet.permission_keys import DISCOVER_HOSTS

K = Resource.Kind
MAX_RESOURCES = 200
CREATE_DENIED = "Your role does not allow creating projects and environments."
NEEDS_ACK = "Confirm that you understand this layout needs separation."
MIXED = (
    "These items are on different servers and adopting them together would share an Odoo "
    "service or PostgreSQL server between environments. Adopt them one server at a time."
)
PROBLEMS = ("needs_separation", "same_project_not_approved")


def _fail(**errors: str) -> ValidationError:
    return ValidationError({key: [text] for key, text in errors.items()})


def resource_ids(value: Any) -> list[int]:
    ok = isinstance(value, list) and 0 < len(value) <= MAX_RESOURCES
    if not ok or not all(type(pk) is int and 0 < pk < 2**63 for pk in value):
        raise _fail(resources=f"Choose between 1 and {MAX_RESOURCES} found items.")
    return sorted(set(value))


def _save(serializer: serializers.BaseSerializer[Any], renames: dict[str, str]) -> Any:
    """Save, with the errors named after the dialog's own fields (both forms have a `name`)."""
    if not serializer.is_valid():
        errors = cast(dict[str, Any], serializer.errors)
        raise ValidationError(
            {renames.get(key, key): [str(e) for e in v] for key, v in errors.items()}
        )
    return save_audited(serializer, cast(Request, serializer.context["request"]).user)


def _project(request: Request, spec: Any) -> Any:
    if type(spec) is int:
        return spec
    if not isinstance(spec, dict) or set(spec) - {"name", "client"}:
        raise _fail(project="Choose a project or name a new one.")
    client = spec.get("client")
    seen = visible_clients(authority_of(request))
    if client is None and seen.count() == 1:  # nothing to choose
        client = seen.get().pk
    data = {"name": spec.get("name"), "client": client}
    return _save(
        ProjectSerializer(data=data, context={"request": request}),
        {"name": "project_name"},
    ).pk


def _environment(request: Request, ctx: AuthorityContext, spec: Any) -> tuple[Environment, bool]:
    """(the environment, whether it was created): an id among the caller's own, or
    {project: id | {name, client}, stage, name}."""
    if type(spec) is int:
        return adoption.chosen_environment(ctx, spec), False
    if not isinstance(spec, dict) or set(spec) - {"project", "stage", "name"}:
        raise _fail(environment="Choose an environment or name a new one.")
    # a new project needs the right to add one; an environment in an existing project its own
    new = isinstance(spec.get("project"), dict)
    if not may_use_list(request, ProjectViewSet if new else EnvironmentViewSet, "POST"):
        raise PermissionDenied(CREATE_DENIED)
    if spec.get("project") is None:
        raise _fail(project="Choose a project.")
    project = _project(request, spec["project"])
    stage = spec.get("stage")
    name = spec.get("name") or (str(stage).capitalize() if stage in Environment.Kind.values else "")
    data = {"project": project, "name": name, "kind": stage}
    environment = _save(
        EnvironmentSerializer(data=data, context={"request": request}),
        {"name": "environment_name", "kind": "stage"},
    )
    return environment, True


def _affected(inventory: AuthorityContext, selected: list[Resource]) -> list[dict[str, Any]]:
    """The runtimes and PostgreSQL servers the assignment touches, as the caller may see them."""
    databases = [r.pk for r in selected if r.kind == K.DATABASE]
    runtimes = {r.pk for r in selected if r.kind == K.RUNTIME}
    runtimes |= set(
        Relation.objects.filter(kind=Relation.Kind.SERVES, target__in=databases).values_list(
            "source_id", flat=True
        )
    )
    servers = Relation.objects.filter(
        Q(kind=Relation.Kind.ON_SERVER, source__in=databases)
        | Q(kind=Relation.Kind.USES_SERVER, source__in=runtimes)
    ).values_list("target_id", flat=True)
    found = (
        visibility.visible_resources(inventory)
        .filter(pk__in=[*runtimes, *servers], kind__in=[K.RUNTIME, K.POSTGRES_SERVER])
        .select_related("host")
        .order_by("kind", "name", "pk")
    )
    derived = {r.pk: visibility.derived_for(inventory, r) for r in found}
    targets = workspace.environment_targets(
        {m["environment"] for d in derived.values() for m in d.get("members", [])}
    )
    return [
        {
            "id": r.pk,
            "name": r.name,
            "kind": r.kind,
            "kind_label": workspace.KIND_LABELS[r.kind],
            "host": r.host_id,
            "host_name": r.host.name if inventory.holds(DISCOVER_HOSTS, "all") else None,
            "isolation": r.derived.get("isolation", "unknown"),
            "isolation_label": workspace.isolation_label(r),
            "isolation_look": workspace.isolation_look(r),
            "members": [targets[m["environment"]] for m in derived[r.pk].get("members", [])],
        }
        for r in found
    ]


def run(request: Request, data: Any, *, commit: bool) -> dict[str, Any]:
    """Adopt the resources into the environment (all or nothing), or only show what that does."""
    if not isinstance(data, dict) or set(data) - {"resources", "environment", "acknowledge"}:
        raise _fail(detail="Expected resources, environment and acknowledge.")
    ids = resource_ids(data.get("resources"))
    ctx = adoption.adopt_context(request.user)
    if not adoption.may_adopt(ctx):
        raise PermissionDenied(reasons.ADOPTION)
    with transaction.atomic():
        adoption.lock_rows(ctx, ids)  # all at once: one after the other is not the scan's order
        # outside the caller's scope looks like a missing item
        resources = list(visibility.visible_resources(ctx).filter(pk__in=ids).order_by("pk"))
        if len(resources) != len(ids):
            raise _fail(resources="One of the found items is no longer there.")
        has_database = any(r.kind == K.DATABASE for r in resources)
        environment, created = (None, False)
        if has_database:
            environment, created = _environment(request, ctx, data.get("environment"))
        elif data.get("environment") is not None:
            raise _fail(environment="Only databases belong to an environment.")
        # databases last: what assigning them says counts for the services accepted here too
        for resource in sorted(resources, key=lambda r: r.kind == K.DATABASE):
            body = (
                {"environment": environment.pk}
                if environment and resource.kind == K.DATABASE
                else {}
            )
            adoption.change_resource(request.user, resource.pk, "accept", body)
        # read now: a new project may have brought the person a new line
        inventory = AuthorityContext.for_user(request.user, permission_keys.VIEW_INVENTORY)
        affected = _affected(inventory, resources)
        problem = any(row["isolation"] in PROBLEMS for row in affected)
        blocked = MIXED if problem and len({r.host_id for r in resources}) > 1 else None
        if commit and blocked:
            raise adoption.Conflict(blocked)
        if commit and problem and data.get("acknowledge") is not True:
            raise _fail(acknowledge=NEEDS_ACK)
        summary = {
            "environment": environment
            and {
                "id": environment.pk,
                "name": environment.name,
                "project": environment.project_id,
                "project_name": environment.project.name,
                "stage": environment.kind,
                "created": created,
            },
            "affected": affected,
            "needs_separation": problem,
            "blocked": blocked,
            "adopted": ids if commit else [],
        }
        if not commit:
            transaction.set_rollback(True)
    return summary


def related(request: Request, ids: list[int]) -> list[dict[str, Any]]:
    """Found items that belong with the selection (an Odoo service's databases, their filestores
    and the proxy routes to it) and that the caller may adopt, so the dialog can pre-check them."""
    ctx = authority_of(request, ADOPT_INVENTORY, CAPABILITY_LEVELS, fresh_in_writes=True)
    # only what the caller may adopt is named: the notes carry the names of the selected items
    ids = list(visibility.visible_resources(ctx).filter(pk__in=ids).values_list("pk", flat=True))
    notes: dict[int, str] = {}
    served = Relation.objects.filter(kind=Relation.Kind.SERVES, source__in=ids)
    for x in served.select_related("source"):
        notes[x.target_id] = f"Database of {x.source.name}"
    routes = Relation.objects.filter(kind=Relation.Kind.ROUTES_TO, target__in=ids)
    for x in routes.select_related("target"):
        notes[x.source_id] = f"Web proxy route to {x.target.name}"
    stored = Relation.objects.filter(kind=Relation.Kind.STORED_IN, source__in={*ids, *notes})
    for x in stored.select_related("source"):
        notes[x.target_id] = f"Filestore of {x.source.name}"
    inventory = authority_of(request, permission_keys.VIEW_INVENTORY, fresh_in_writes=True)
    found = visibility.visible_resources(inventory).filter(
        pk__in=set(notes) - set(ids), state=Resource.State.CANDIDATE
    )
    return sorted(
        (
            {
                "id": r.pk,
                "name": r.name,
                "kind": r.kind,
                "kind_label": workspace.KIND_LABELS[r.kind],
                "note": notes[r.pk],
            }
            for r in found
            if not adoption.check_adopt(ctx, r)
        ),
        key=lambda row: (row["kind"], row["name"]),
    )
