"""What discovery brings to the shell (`base/shell_parts.py`): environments that nobody checked,
suggested changes, and resources that need a person."""

from collections.abc import Iterable
from typing import Any

from django.db.models import QuerySet
from rest_framework.request import Request

from base.accounts.models import ADMINISTRATOR
from base.shell import environment_address
from base.shell_parts import (
    LATER,
    SOON,
    URGENT,
    AttentionKind,
    AttentionSource,
    SearchKind,
    attention_item,
)
from base.tenancy.api import EnvironmentViewSet
from base.tenancy.models import Environment
from discovery import adoption, workspace
from discovery.api import ProposalViewSet, ResourceViewSet
from discovery.attention import separations
from discovery.models import DriftProposal, Resource
from discovery.observation import observed_environments
from fleet.permission_keys import DISCOVER_HOSTS


def _environments(request: Request, freshness: str) -> list[tuple[Environment, dict[str, Any]]]:
    return [(env, o) for env, o in observed_environments(request) if o["freshness"] == freshness]


def _environment_items(
    request: Request, kind: AttentionKind, freshness: str
) -> list[dict[str, Any]]:
    return [
        attention_item(
            f"{freshness}_environment",
            env,
            env.name,
            obs["observed_at"] or env.client.created_at,
            environment_address(env),
            {env.client_id},
            env.kind == "production",
            kind.list_detail,  # one alone says what the line of several says
        )
        for env, obs in _environments(request, freshness)
    ]


def _environment_source(
    kind: AttentionKind, freshness: str, permission: str = ""
) -> AttentionSource:
    return AttentionSource(
        lambda request, view: _environment_items(request, kind, freshness),
        (kind,),
        viewset=EnvironmentViewSet,
        permission=permission,
        clients=lambda request, view: [e.client_id for e, _ in _environments(request, freshness)],
    )


def _open_proposals(view: Any) -> QuerySet[DriftProposal]:
    found: QuerySet[DriftProposal] = view.get_queryset().filter(state="open")
    return found


def _proposal_clients(request: Request, view: Any) -> Iterable[int | None]:
    return _open_proposals(view).values_list("resource__environment__client_id", flat=True)


def _proposal_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    for proposal in _open_proposals(view):
        resource = proposal.resource
        client_id = resource.environment.client_id if resource.environment else None
        route = _resource_route(view.authority, resource)
        items.append(
            attention_item(
                "open_proposal",
                proposal,
                resource.name,
                proposal.created_at,
                route,
                {client_id} if client_id else set(),
            )
        )
    return items


def _resource_clients(request: Request, view: Any) -> Iterable[int | None]:
    """Of the shared services; a database that nobody adopted belongs to no client."""
    return [
        client
        for _, members in separations(view.authority)
        for client in {m["client"] for m in members}
    ]


def _resource_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    if adoption.may_adopt(view.adoption_authority):
        for resource in view.get_queryset().filter(
            kind="database", state="candidate", environment__isnull=True, adoption_visible=True
        ):
            label = f"Database {resource.name} on a host"
            route = _resource_route(view.authority, resource)
            items.append(
                attention_item(
                    "unassigned_database", resource, label, resource.first_seen, route, set()
                )
            )
    shared = separations(view.authority)
    seen = {m["environment"] for _, members in shared for m in members}
    names = workspace.environment_targets(seen)
    production = set(
        Environment.objects.filter(pk__in=seen, kind="production").values_list("pk", flat=True)
    )
    for resource, members in shared:
        label = _separation_label(resource, [names[m["environment"]]["name"] for m in members])
        route = _resource_route(view.authority, resource)
        clients = {m["client"] for m in members}
        items.append(
            attention_item(
                resource.derived["isolation"],
                resource,
                label,
                resource.first_seen,
                route,
                clients,
                any(m["environment"] in production for m in members),
            )
        )
    return items


def _separation_label(resource: Resource, visible: list[str]) -> str:
    """Names what is shared and, of the environments sharing it, only those the caller sees."""
    kind = workspace.KIND_LABELS[resource.kind]
    sharing = len(resource.derived.get("members", []))
    mine = ", ".join(visible)
    if len(visible) == sharing:
        who = f"used by {mine}"
    else:
        who = "shared with other environments" + (f", including {mine}" if mine else "")
    database = resource.kind == "database"
    named = f"{kind} {resource.name}" if database else f"{resource.name} ({kind})"
    return f"{named} is {who}"


def _resource_route(ctx: Any, resource: Any) -> str:
    """The server workspace with the resource selected, else the address that finds it."""
    env = resource.environment if resource.environment_id else None
    route = workspace.resource_route(
        resource, servers=ctx.holds(DISCOVER_HOSTS, "all"), project=env and env.project_id
    )
    return route or f"/resources/{resource.pk}"


ATTENTION = [
    _environment_source(
        AttentionKind("stale_environment", "Out of date", SOON, "warning", "clock"), "stale"
    ),
    # a line only an administrator can act on; it opens the list filtered to exactly these
    _environment_source(
        AttentionKind(
            "unknown_environment",
            "Not checked yet",
            LATER,
            "neutral",
            "unknown",
            list_route="/environments?filter=not_checked",
            list_items="environments",
            list_detail="A part is not adopted or no longer found: scan the server, "
            "then adopt what was found.",
        ),
        "unknown",
        ADMINISTRATOR,
    ),
    AttentionSource(
        _proposal_items,
        (AttentionKind("open_proposal", "Suggested change", LATER, "info", "bell"),),
        viewset=ProposalViewSet,
        clients=_proposal_clients,
    ),
    AttentionSource(
        _resource_items,
        (
            AttentionKind("unassigned_database", "Not adopted", LATER, "neutral", "clock"),
            AttentionKind("needs_separation", "Needs separation", URGENT, "danger", "cross"),
            AttentionKind(
                "same_project_not_approved",
                "Same project and host, not approved",
                SOON,
                "warning",
                "warning",
            ),
        ),
        viewset=ResourceViewSet,
        clients=_resource_clients,
    ),
]

SEARCH = [
    SearchKind(
        "resource", "resources", ResourceViewSet, sequence=50, openable=workspace.with_a_page
    )
]
