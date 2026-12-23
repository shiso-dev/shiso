"""What discovery adds to a client's attention count (the rest of the overview is in `shiso`)."""

from collections.abc import Iterator
from typing import Any

from rest_framework.request import Request

from base.accounts.list_permissions import list_view
from base.tenancy.api import EnvironmentViewSet
from discovery import visibility
from discovery.api import ProposalViewSet, ResourceViewSet
from discovery.models import Resource
from discovery.observation import environment_resources, observation, sampled_for

SHARED_KINDS = (Resource.Kind.RUNTIME, Resource.Kind.POSTGRES_SERVER)


def separations(view: Any) -> list[tuple[Resource, list[dict[str, Any]]]]:
    """Odoo services and PostgreSQL servers that several environments share (decision 0128), each
    with the sharing environments this person may see (`derived_for`), nobody else's."""
    # shortcut: `derived_for` asks one query per PostgreSQL server of a scoped caller.
    found = view.get_queryset().filter(
        kind__in=SHARED_KINDS,
        state=Resource.State.ADOPTED,
        derived__isolation__in=("needs_separation", "same_project_not_approved"),
    )
    return [
        (r, visibility.derived_for(view.authority, r).get("members", []))
        for r in found.select_related("environment")
    ]


def attention_clients(request: Request) -> Iterator[int | None]:
    if view := list_view(request, EnvironmentViewSet):
        environments = list(view.get_queryset())
        resources = environment_resources([env.pk for env in environments])
        sampled = sampled_for([r for rows in resources.values() for r in rows])
        for env in environments:
            if observation(resources[env.pk], sampled=sampled)["freshness"] in {"stale", "unknown"}:
                yield env.client_id
    if view := list_view(request, ProposalViewSet):
        yield from (
            view.get_queryset()
            .filter(state="open")
            .values_list("resource__environment__client_id", flat=True)
        )
    if view := list_view(request, ResourceViewSet):
        for _, members in separations(view):
            yield from {m["client"] for m in members}
