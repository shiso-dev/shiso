"""What base brings to the shell (`base/shell_parts.py`)."""

from typing import Any

from base.shell_parts import Pin, SearchKind
from base.tenancy.api import ClientViewSet, EnvironmentViewSet, ProjectViewSet


def _environment_context(environment: Any) -> str:
    return f"{environment.project.name} · {environment.client.name}"


def _environment_address(environment: Any) -> str:
    """An environment opens inside its project's workspace."""
    return f"/projects/{environment.project_id}?view=workspace&child={environment.pk}"


SEARCH = [
    SearchKind("client", "clients", ClientViewSet, sequence=10),
    SearchKind(
        "project",
        "projects",
        ProjectViewSet,
        sequence=20,
        related=("client",),
        context=lambda project: str(project.client.name),
    ),
    SearchKind(
        "environment",
        "environments",
        EnvironmentViewSet,
        sequence=30,
        related=("project", "client"),
        context=_environment_context,
        address=_environment_address,
    ),
]

PINS = [Pin("project", "projects", ProjectViewSet)]
