"""What backup brings to the shell (`base/shell_parts.py`): backups that SHISO did not start. One
that failed is a failed operation, which fleet shows."""

from collections.abc import Iterable
from typing import Any

from django.db.models import Exists, OuterRef, Q, QuerySet
from rest_framework.request import Request

from backup.api import BackupViewSet
from backup.models import Backup
from base.shell import environment_address
from base.shell_parts import URGENT, AttentionKind, AttentionSource, attention_item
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


ATTENTION = [
    AttentionSource(
        _items,
        (
            AttentionKind(
                "foreign_backup", "A backup that SHISO did not start", URGENT, "warning", "warning"
            ),
        ),
        viewset=BackupViewSet,
        clients=_clients,
    )
]
