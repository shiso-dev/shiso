"""What monitoring brings to the shell (`base/shell_parts.py`): open incidents."""

from collections.abc import Iterable
from typing import Any

from django.db.models import Q, QuerySet
from rest_framework.request import Request

from base.shell_parts import URGENT, AttentionKind, AttentionSource, attention_item
from base.view_engine.looks import look
from fleet.shell import operation_names
from monitoring.incident_api import IncidentViewSet, counted_operations
from monitoring.models import Incident
from monitoring.models.incident import ACTIVE
from monitoring.readings import counted_by, failed_operations


def _open_incidents(view: Any) -> QuerySet[Incident]:
    found: QuerySet[Incident] = view.get_queryset().filter(state="open")
    return found


def _active_incidents(request: Request, view: Any) -> list[dict[str, Any]]:
    """The open and the taken over ones, read once for the numbers on the clients and for what
    they cover."""
    cached: list[dict[str, Any]] | None = getattr(request, "active_incidents", None)
    if cached is None:
        found = view.get_queryset().filter(state__in=ACTIVE)
        cached = list(
            found.values(
                "state",
                "host_id",
                "environment_id",
                "environment__client_id",
                "opened_at",
                "last_seen_at",
                "rule__event_type",
                "rule__metric",
            )
        )
        request.active_incidents = cached  # type: ignore[attr-defined]
    return cached


def _incident_clients(request: Request, view: Any) -> Iterable[int | None]:
    incidents = _active_incidents(request, view)
    return [row["environment__client_id"] for row in incidents if row["state"] == "open"]


def _incident_covers(request: Request, view: Any) -> Iterable[tuple[str, str]]:
    """The offline row of a server that an incident is about, and the failed operations that an
    "operation failed" incident counted. One taken over covers them too: it is on Incidents."""
    covered, counted = [], Q()
    for row in _active_incidents(request, view):
        if row["rule__event_type"] == "agent_offline" and row["host_id"] is not None:
            covered.append(("offline_host", str(row["host_id"])))
        elif row["rule__metric"] == "operation.failed" and row["environment_id"] is not None:
            counted |= counted_by(row)
    if counted:
        found = failed_operations().filter(counted).values_list("pk", flat=True)
        covered += [("failed_operation", str(pk)) for pk in found]
    return covered


def _incident_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    found = list(_open_incidents(view).select_related("environment", "rule"))
    counted = counted_operations(request, found)
    newest = [operations[0] for operations in counted.values()]
    names = dict(zip((one.pk for one in newest), operation_names(request, newest), strict=True))
    for incident in found:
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
        if incident.pk in counted:  # the newest one; the row's name already says where
            name = names[counted[incident.pk][0].pk].removesuffix(f" on {incident.subject}")
            item["detail"] += f" \u00b7 {name}"
        items.append({**item, "tone": shown["tone"], "icon": shown["icon"]})
    return items


ATTENTION = [
    AttentionSource(
        _incident_items,
        (AttentionKind("open_incident", "Open incident", URGENT, "danger", "warning", first=True),),
        viewset=IncidentViewSet,
        clients=_incident_clients,
        covers=_incident_covers,
    )
]
