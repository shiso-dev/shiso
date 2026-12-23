"""What monitoring brings to the shell (`base/shell_parts.py`): open incidents."""

from typing import Any

from rest_framework.request import Request

from base.shell_parts import URGENT, AttentionKind, AttentionSource, attention_item
from monitoring.incident_api import IncidentViewSet


def _incident_items(request: Request, view: Any) -> list[dict[str, Any]]:
    """Open incidents only; the client counts come from `monitoring.extensions`."""
    return [
        attention_item(
            "open_incident",
            incident,
            incident.subject,
            incident.opened_at,
            f"/incidents/{incident.pk}",
            {incident.environment.client_id} if incident.environment else set(),
            incident.environment is not None and incident.environment.kind == "production",
        )
        for incident in view.get_queryset().filter(state="open").select_related("environment")
    ]


ATTENTION = [
    AttentionSource(
        _incident_items,
        (AttentionKind("open_incident", "Open incident", URGENT, "danger", "warning"),),
        viewset=IncidentViewSet,
    )
]
