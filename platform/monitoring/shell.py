"""What monitoring brings to the shell (`base/shell_parts.py`): open incidents."""

from collections.abc import Iterable
from typing import Any

from django.db.models import Q, QuerySet
from rest_framework.request import Request

from base.shell_parts import URGENT, AttentionKind, AttentionSource, attention_item
from base.view_engine.looks import look
from monitoring.incident_api import IncidentViewSet
from monitoring.models import Incident
from monitoring.models.incident import ACTIVE
from monitoring.readings import MINUTE, failed_operations


def _open_incidents(view: Any) -> QuerySet[Incident]:
    found: QuerySet[Incident] = view.get_queryset().filter(state="open")
    return found


def _incident_clients(request: Request, view: Any) -> Iterable[int | None]:
    return _open_incidents(view).values_list("environment__client_id", flat=True)


def _incident_covers(request: Request, view: Any) -> Iterable[tuple[str, str]]:
    """The offline row of a server that an incident is about, and the failed operations that an
    "operation failed" incident counted. One taken over covers them too: it is on Incidents."""
    active = view.get_queryset().filter(state__in=ACTIVE)
    hosts = active.filter(rule__event_type="agent_offline", host__isnull=False)
    covered = [("offline_host", str(pk)) for pk in hosts.values_list("host_id", flat=True)]
    counted = Q()
    failing = active.filter(rule__metric="operation.failed", environment__isnull=False)
    for environment, since, last in failing.values_list(
        "environment_id", "opened_at", "last_seen_at"
    ):  # both are the minutes the evaluator judged
        counted |= Q(
            target_rows__target_environment_id=environment,
            updated_at__gte=since,
            updated_at__lt=last + MINUTE,
        )
    if counted:
        found = failed_operations().filter(counted).values_list("pk", flat=True)
        covered += [("failed_operation", str(pk)) for pk in found]
    return covered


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
        covers=_incident_covers,
    )
]
