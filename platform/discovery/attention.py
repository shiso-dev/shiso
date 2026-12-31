"""The services that several environments share, for Attention (`shell.py`)."""

from typing import Any

from base.accounts.authority import AuthorityContext
from discovery import visibility
from discovery.models import Resource

SHARED_KINDS = (Resource.Kind.RUNTIME, Resource.Kind.POSTGRES_SERVER)


def separations(ctx: AuthorityContext) -> list[tuple[Resource, list[dict[str, Any]]]]:
    """Odoo services and PostgreSQL servers that several environments share (decision 0128), each
    with the sharing environments this person may see (`members_for`), nobody else's."""
    found = visibility.visible_resources(ctx).filter(
        kind__in=SHARED_KINDS,
        state=Resource.State.ADOPTED,
        derived__isolation__in=("needs_separation", "same_project_not_approved"),
    )
    return [(r, visibility.members_for(ctx, r)) for r in found.select_related("environment")]
