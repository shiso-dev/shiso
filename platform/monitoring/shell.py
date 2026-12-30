"""What monitoring brings to the shell (`base/shell_parts.py`): open incidents."""

from collections.abc import Iterable
from typing import Any

from django.db.models import QuerySet
from rest_framework.request import Request

from base.shell_parts import URGENT, AttentionKind, AttentionSource, attention_item
from base.view_engine.looks import look
from monitoring.incident_api import IncidentViewSet
from monitoring.models import Incident


def _open_incidents(view: Any) -> QuerySet[Incident]:
    found: QuerySet[Incident] = view.get_queryset().filter(state="open")
    return found


def _incident_clients(request: Request, view: Any) -> Iterable[int | None]:
    return _open_incidents(view).values_list("environment__client_id", flat=True)


def _incident_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    for incident in _open_incidents(view).select_related("environment", "rule"):
        # its severity's word, colour and icon, as in the list of incidents
        shown = look("monitoring.Incident", "severity", incident.severity)
        item = attention_item(
            "open_incident",
            incident,
            incident.subject,
            incident.opened_at,
            f"/incidents/{incident.pk}",
            {incident.environment.client_id} if incident.environment else set(),
            incident.environment is not None and incident.environment.kind == "production",
            detail=f"{shown['label']} \u00b7 {incident.rule.label}",
        )
        items.append({**item, "tone": shown["tone"], "icon": shown["icon"]})
    return items


ATTENTION = [
    AttentionSource(
        _incident_items,
        (AttentionKind("open_incident", "Open incident", URGENT, "danger", "warning", first=True),),
        viewset=IncidentViewSet,
        clients=_incident_clients,
    )
]
