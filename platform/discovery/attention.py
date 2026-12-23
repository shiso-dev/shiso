"""The services that several environments share, for Attention (`shell.py`)."""

from typing import Any

from discovery import visibility
from discovery.models import Resource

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
