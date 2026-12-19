"""Maintenance windows (Q15): inside one, the alerts of its scope are recorded and not sent."""

from datetime import datetime

from monitoring.models import AlertRule, Incident, MaintenanceWindow

Windows = list[tuple[int | None, int | None]]  # (environment id, project id) of each active window


def active(now: datetime) -> Windows:
    """The windows holding at `now`; overlapping ones simply both count (their union)."""
    return list(
        MaintenanceWindow.objects.filter(starts_at__lte=now, ends_at__gt=now).values_list(
            "environment_id", "project_id"
        )
    )


def holds(windows: Windows, rule: AlertRule, incident: Incident) -> bool:
    environment = incident.environment
    if not rule.holdable or environment is None:
        return False
    return any(e == environment.pk or p == environment.project_id for e, p in windows)
