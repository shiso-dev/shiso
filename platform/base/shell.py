"""What base brings to the shell (`base/shell_parts.py`)."""

from datetime import timedelta
from operator import attrgetter
from types import SimpleNamespace
from typing import Any

from django.utils import timezone
from rest_framework.request import Request

from base import scheduling
from base.accounts.models import ADMINISTRATOR
from base.configuration.api import SettingViewSet
from base.runner import runs
from base.shell_parts import (
    URGENT,
    AttentionKind,
    AttentionSource,
    Pin,
    SearchKind,
    attention_item,
    no_clients,
)
from base.tenancy.api import ClientViewSet, EnvironmentViewSet, ProjectViewSet

QUIET = timedelta(hours=3)  # at least; else three runs of the job that runs most often


def _scheduled_work(request: Request, view: Any) -> list[dict[str, Any]]:
    """One row when no job at all has run well for a while: the workers do not run. A single job
    that stops is an alert of `monitoring`, which a worker judges."""
    # Only a job that runs a command says when it ran well.
    every = [job.every for job in scheduling.prune_jobs() if job.enabled]
    if not every:
        return []
    since = runs.any_job_since()
    if timezone.now() - since < max(QUIET, 3 * min(every)):
        return []
    # There is no page about the workers; a run that failed stands in the audit log.
    return [
        attention_item(
            "scheduled_work",
            SimpleNamespace(pk="workers"),
            "Scheduled work",
            since,
            "/audit-log?filter=failed",
            set(),
        )
    ]


ATTENTION = [
    AttentionSource(
        _scheduled_work,
        (AttentionKind("scheduled_work", "Not running", URGENT, "danger", "cross"),),
        permission=ADMINISTRATOR,
        clients=no_clients,
    )
]


def _environment_context(environment: Any) -> str:
    return f"{environment.project.name} · {environment.client.name}"


def environment_address(environment: Any) -> str:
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
        address=environment_address,
    ),
    SearchKind("setting", "configuration", SettingViewSet, sequence=70, label=attrgetter("label")),
]

PINS = [Pin("project", "projects", ProjectViewSet)]
