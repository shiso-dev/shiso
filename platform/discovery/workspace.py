"""How a server's workspace groups, ranks and words what was found on it (decisions 0110, 0116)."""

from collections.abc import Iterable
from typing import Any

from django.db.models import Q, QuerySet

from base.accounts.authority import AuthorityContext
from base.tenancy.models import Environment
from base.view_engine.looks import look
from discovery.capabilities import effective_value
from discovery.models import Relation, Resource
from discovery.read_serializers import resource_status
from fleet.permission_keys import DISCOVER_HOSTS

K = Resource.Kind
ODOO, POSTGRES, PROXY, FOUND = "Odoo services", "PostgreSQL", "Web proxy", "Found but not adopted"
GROUPS = (ODOO, POSTGRES, PROXY, FOUND)
KIND_GROUPS: dict[str, str] = {
    K.RUNTIME: ODOO,
    K.FILESTORE: ODOO,  # the data directory of an Odoo service
    K.POSTGRES_SERVER: POSTGRES,
    K.DATABASE: POSTGRES,
    K.ROUTE: PROXY,
}
KIND_LABELS: dict[str, str] = {kind: kind.label for kind in K}  # the model's own wording
# (kind, derived isolation) -> the wording of spec-wording.md
ISOLATION_LABELS: dict[tuple[str, str], str] = {
    (K.RUNTIME, "own"): "Own Odoo service",
    (K.RUNTIME, "needs_separation"): "Needs separation",
    (K.POSTGRES_SERVER, "own"): "Own PostgreSQL server",
    (K.POSTGRES_SERVER, "needs_separation"): "Needs separation",
    (K.POSTGRES_SERVER, "same_project_not_approved"): "Same project and host, not approved",
}
NOT_KNOWN = "Not known yet"
ISOLATION_LOOK = Resource.status_look["isolation_label"]


# The mark of an environment in the side list and its place in the project's table.
MARK_TONES = ("danger", "warning")  # worst first; any other tone comes after
MOST = 9_999


def mark(label: str, tone: str, incidents: int = 0) -> dict[str, Any]:
    """Critical before warning, then the more open incidents, then the name (the list's order)."""
    place = MARK_TONES.index(tone) if tone in MARK_TONES else len(MARK_TONES)
    return {"label": label, "tone": tone, "rank": place * (MOST + 1) + MOST - min(incidents, MOST)}


def last_check(freshness: str) -> str:
    """The words for a check that is old; empty when it is not."""
    if freshness not in ("stale", "offline"):
        return ""
    return f"Last check: {look('discovery.Resource', 'observation', freshness)['label'].lower()}"


def workspace_group(resource: Resource) -> str:
    """The pane group; rejected and gone resources are not part of what runs on the server."""
    if resource.state == Resource.State.CANDIDATE:
        return FOUND
    if resource.state == Resource.State.ADOPTED:
        return KIND_GROUPS.get(resource.kind, "")
    return ""


def workspace_rank(resource: Resource, freshness: str) -> int:
    """0 needs separation, 1 a stale, offline or failed observation, 2 the rest."""
    if resource.derived.get("isolation") == "needs_separation":
        return 0
    if freshness in ("stale", "offline") or resource_status(resource)["state"] == "failed":
        return 1
    return 2


def isolation_label(resource: Resource) -> str | None:
    if resource.kind not in (K.RUNTIME, K.POSTGRES_SERVER):
        return None
    return ISOLATION_LABELS.get((resource.kind, resource.derived.get("isolation")), NOT_KNOWN)


def isolation_look(resource: Resource) -> dict[str, str] | None:
    label = isolation_label(resource)
    return None if label is None else look("discovery.Resource", "isolation_label", label)


def environment_title(env: Environment) -> str:
    """An environment with its project, wherever a name alone does not say whose it is."""
    project = f"{env.project.name} / "
    return env.name if env.name.startswith(project) else project + env.name


def environment_targets(ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """Link targets (`type`, `id`, `name`, `project`) for environments the caller already sees."""
    found = Environment.objects.filter(pk__in=set(ids)).select_related("project")
    return {
        env.pk: {
            "type": "environment",
            "id": env.pk,
            "project": env.project_id,
            "name": environment_title(env),
        }
        for env in found
    }


def _worst(resources: list[Resource]) -> Resource | None:
    order = ("needs_separation", "same_project_not_approved", "unknown", "own")
    return min(
        resources,
        key=lambda r: (
            order.index(r.derived["isolation"]) if r.derived.get("isolation") in order else 2
        ),
        default=None,
    )


def environment_sharing(
    env_resources: list[Resource], visible: QuerySet[Resource], opens_servers: bool
) -> dict[str, Any]:
    """How an environment's Odoo service and PostgreSQL server are shared, from the resources the
    caller may see: the wording of each, and those resources, as link targets for whoever may open
    servers."""
    runtimes = [r.pk for r in env_resources if r.kind == K.RUNTIME]
    databases = [r.pk for r in env_resources if r.kind == K.DATABASE]
    servers = Relation.objects.filter(
        Q(kind=Relation.Kind.ON_SERVER, source_id__in=databases)
        | Q(kind=Relation.Kind.USES_SERVER, source_id__in=runtimes)
    ).values("target_id")
    seen = list(visible.filter(Q(pk__in=runtimes) | Q(pk__in=servers)).select_related("host"))
    runtime = _worst([r for r in seen if r.kind == K.RUNTIME])
    server = _worst([r for r in seen if r.kind == K.POSTGRES_SERVER])
    return {
        "runtime_sharing": runtime and isolation_label(runtime),
        "server_sharing": server and isolation_label(server),
        "sharing_resources": [
            {"type": "resource", "id": r.pk, "name": r.name}
            | ({"host": r.host_id} if opens_servers else {})
            for r in sorted(seen, key=lambda r: (r.kind, r.pk))
        ]
        or None,
    }


def looks_like(resource: Resource, derived: dict[str, Any]) -> str:
    """What a found item looks like at a glance: version, edition and databases of an Odoo
    service, or how many services use a PostgreSQL server (isolation has its own column)."""
    if resource.kind == K.RUNTIME:
        version, edition = (
            effective_value(resource, "version"),
            effective_value(resource, "edition"),
        )
        known = [v for v in (version, edition) if v != "unknown"]
        count = len(derived.get("databases", []))
        databases = f"{count} database{'' if count == 1 else 's'}"
        return " · ".join([" ".join(known) if known else "No version yet", databases])
    if resource.kind == K.POSTGRES_SERVER:
        count = len(derived.get("shared_by", []))
        return f"Used by {count} Odoo service{'' if count == 1 else 's'}"
    return ""


def opens_servers(ctx: AuthorityContext) -> bool:
    return ctx.holds(DISCOVER_HOSTS, "all")


def with_a_page(ctx: AuthorityContext, resources: QuerySet[Resource]) -> QuerySet[Resource]:
    """Those of `resources` that `resource_route` gives this caller an address."""
    if opens_servers(ctx):
        return resources
    return resources.filter(environment_id__in=ctx.environment_ids)


def resource_route(resource: Resource, *, servers: bool, project: int | None) -> str | None:
    """Where a link to a resource opens: its server's workspace with it selected, for whoever
    may open servers (decision 0127); anyone else reaches a database through its environment
    (`project` is that environment's project)."""
    if servers:
        return f"/hosts/{resource.host_id}?view=workspace&child={resource.pk}"
    if resource.environment_id and project is not None:
        return f"/projects/{project}?view=workspace&child={resource.environment_id}"
    return None
