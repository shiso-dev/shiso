"""What this module brings to the shell (`base/shell_parts.py`): repositories that SHISO could not
read for a day, one line each."""

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from django.db.models import QuerySet
from django.utils import timezone
from rest_framework.request import Request

from base.shell_parts import SOON, AttentionKind, AttentionSource, attention_item
from source.api import RepositoryViewSet
from source.models import Repository

SILENT_FOR = timedelta(days=1)


def _silent(view: Any) -> QuerySet[Repository]:
    """Whatever the reason, also when SHISO's own looks do not run. Not one that never worked:
    whoever adds it is still busy with it."""
    found: QuerySet[Repository] = view.get_queryset()
    return found.filter(reached_at__lt=timezone.now() - SILENT_FOR)


def _clients(request: Request, view: Any) -> Iterable[int | None]:
    return _silent(view).values_list("project__client_id", flat=True)


def _items(request: Request, view: Any) -> list[dict[str, Any]]:
    return [
        attention_item(
            "silent_repository",
            repository,
            f"{repository.address} ({repository.project.name})",
            repository.reached_at,
            f"/repositories/{repository.pk}",
            {repository.project.client_id},
        )
        for repository in _silent(view)
    ]


ATTENTION = [
    AttentionSource(
        _items,
        (
            AttentionKind(
                "silent_repository",
                "Repository not reached for one day",
                SOON,
                "warning",
                "warning",
            ),
        ),
        viewset=RepositoryViewSet,
        clients=_clients,
    )
]
