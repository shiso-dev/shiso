"""What discovery brings to the shell (`base/shell_parts.py`): environments that nobody checked,
suggested changes, and resources that need a person."""

from collections.abc import Iterable
from typing import Any

from django.db.models import QuerySet
from rest_framework.request import Request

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
from discovery.observation import environment_resources, observation, sampled_for
from fleet.permission_keys import DISCOVER_HOSTS


def _unchecked_environments(view: Any) -> list[tuple[Environment, dict[str, Any]]]:
    """The environments whose last check is too old or missing, each with its observation."""
    environments = list(view.get_queryset())
    grouped = environment_resources([env.pk for env in environments])
    sampled = sampled_for([r for rows in grouped.values() for r in rows])
    observed = [(env, observation(grouped[env.pk], sampled=sampled)) for env in environments]
    return [(env, obs) for env, obs in observed if obs["freshness"] in ("stale", "unknown")]


def _environment_clients(request: Request, view: Any) -> Iterable[int | None]:
    return [env.client_id for env, _ in _unchecked_environments(view)]


def _environment_items(request: Request, view: Any) -> list[dict[str, Any]]:
    return [
        attention_item(
            f"{obs['freshness']}_environment",
            env,
            env.name,
            obs["observed_at"] or env.client.created_at,
            environment_address(env),
            {env.client_id},
            env.kind == "production",
        )
        for env, obs in _unchecked_environments(view)
    ]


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
    return [client for _, members in separations(view) for client in {m["client"] for m in members}]


def _resource_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    if adoption.may_adopt(view.adoption_authority):
        for resource in view.get_queryset().filter(
            kind="database", state="candidate", environment__isnull=True, adoption_visible=True
        ):
            label = f"{resource.name}, a database on a host"
            route = _resource_route(view.authority, resource)
            items.append(
                attention_item(
                    "unassigned_database", resource, label, resource.first_seen, route, set()
                )
            )
    shared = separations(view)
    names = workspace.environment_targets(
        {m["environment"] for _, members in shared for m in members}
    )
    for resource, members in shared:
        label = _separation_label(resource, [names[m["environment"]]["name"] for m in members])
        route = _resource_route(view.authority, resource)
        clients = {m["client"] for m in members}
        items.append(
            attention_item(
                resource.derived["isolation"], resource, label, resource.first_seen, route, clients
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
    return f"{resource.name} ({kind}) is {who}."


def _resource_route(ctx: Any, resource: Any) -> str:
    """The server workspace with the resource selected, else the address that finds it."""
    env = resource.environment if resource.environment_id else None
    route = workspace.resource_route(
        resource, servers=ctx.holds(DISCOVER_HOSTS, "all"), project=env and env.project_id
    )
    return route or f"/resources/{resource.pk}"


ATTENTION = [
    AttentionSource(
        _environment_items,
        (
            AttentionKind("stale_environment", "Out of date", SOON, "warning", "clock"),
            AttentionKind("unknown_environment", "Not checked yet", SOON, "neutral", "unknown"),
        ),
        viewset=EnvironmentViewSet,
        clients=_environment_clients,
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

SEARCH = [SearchKind("resource", "resources", ResourceViewSet, sequence=50)]
