"""What backup brings to the shell (`base/shell_parts.py`): backups that SHISO did not start, and
what the backups say about Odoo Enterprise. A backup that failed is a failed operation, which
fleet shows."""

from collections.abc import Iterable
from typing import Any

from django.db.models import Exists, OuterRef, Q, QuerySet
from rest_framework.request import Request

from backup import enterprise, texts
from backup.api import BackupViewSet
from backup.models import Backup, BackupCopy
from base.accounts.models import ADMINISTRATOR
from base.shell import environment_address
from base.shell_parts import (
    SOON,
    URGENT,
    AttentionKind,
    AttentionSource,
    attention_item,
    no_clients,
)
from fleet.agents import tools
from fleet.agents.api import latest_agent
from fleet.agents.models import Host
from fleet.permission_keys import DISCOVER_HOSTS


def _foreign(view: Any) -> QuerySet[Backup]:
    """The newest one of each database, at the backup that it came after. Such a run may have
    deleted what SHISO knew, so it stays until a complete backup of SHISO's own started later."""
    newer = Backup.objects.filter(
        Q(complete=True) | Q(foreign_at__isnull=False),
        environment=OuterRef("environment"),
        database=OuterRef("database"),
        started_at__gt=OuterRef("started_at"),
    )
    found: QuerySet[Backup] = view.get_queryset().filter(
        ~Exists(newer), foreign_at__isnull=False, environment__isnull=False
    )
    return found


def _clients(request: Request, view: Any) -> Iterable[int | None]:
    return _foreign(view).values_list("environment__client_id", flat=True)


def _items(request: Request, view: Any) -> list[dict[str, Any]]:
    servers = view.authority.holds(DISCOVER_HOSTS, "all")
    items = []
    for row in _foreign(view):
        environment = row.environment
        assert environment is not None  # `_foreign`
        label = f"{row.database_name}, {environment.name}"
        if servers and row.database:  # other clients may be on it: not everybody learns its name
            label += f", on the server {row.database.host.name}"
        items.append(
            attention_item(
                "foreign_backup",
                row,
                label,
                row.foreign_at,
                environment_address(environment),
                {environment.client_id},
                environment.kind == "production",
            )
        )
    return items


def _outdated(request: Request, view: Any) -> list[dict[str, Any]]:
    """Servers where a send found no restic and whose agent cannot get it: it takes it only at
    the version SHISO serves."""
    if not (release := tools.release_version()):
        return []
    copies = BackupCopy.objects.filter(error="restic_missing")
    hosts = Host.objects.filter(pk__in=copies.values("backup__database__host_id")).prefetch_related(
        "agents"
    )
    return [
        attention_item(
            "agent_update_needed",
            host,
            host.name,
            agent.last_seen or host.created_at,
            f"/hosts/{host.pk}",
            set(),
            detail=texts.AGENT_UPDATE_NEEDED,
        )
        for host in hosts
        if (agent := latest_agent(host)) and agent.agent_version != release
    ]


ATTENTION = [
    AttentionSource(
        _outdated,
        (AttentionKind("agent_update_needed", "Update the agent", URGENT, "danger", "cross"),),
        permission=ADMINISTRATOR,
        clients=no_clients,
    ),
    AttentionSource(
        _items,
        (
            AttentionKind(
                "foreign_backup", "A backup that SHISO did not start", URGENT, "warning", "warning"
            ),
        ),
        viewset=BackupViewSet,
        clients=_clients,
    ),
    AttentionSource(
        enterprise.items,
        (
            AttentionKind("enterprise_ended", "Odoo Enterprise ended", URGENT, "danger", "cross"),
            AttentionKind(
                "enterprise_ends_soon", "Odoo Enterprise ends soon", SOON, "warning", "warning"
            ),
            AttentionKind(
                "enterprise_not_checked",
                "Odoo's weekly check is overdue",
                SOON,
                "warning",
                "clock",
            ),
            AttentionKind("same_odoo_id", "Same Odoo ID", SOON, "warning", "warning"),
        ),
        viewset=BackupViewSet,
        clients=enterprise.clients,
    ),
]
