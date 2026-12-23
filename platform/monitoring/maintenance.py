"""Maintenance windows (Q15): inside one, the alerts of its scope are recorded and not sent."""

from datetime import datetime

from monitoring.models import AlertRule, Incident, MaintenanceWindow

Windows = list[tuple[int | None, int | None]]  # (environment id, project id) of each active window
Ended = list[tuple[int | None, int | None, datetime]]  # the same of a past window, and its end


def active(now: datetime) -> Windows:
    """The windows holding at `now`; overlapping ones simply both count (their union)."""
    return list(
        MaintenanceWindow.objects.filter(starts_at__lte=now, ends_at__gt=now).values_list(
            "environment_id", "project_id"
        )
    )


def ended(since: datetime, now: datetime) -> Ended:
    """The windows that ended after `since`."""
    return list(
        MaintenanceWindow.objects.filter(ends_at__gt=since, ends_at__lte=now).values_list(
            "environment_id", "project_id", "ends_at"
        )
    )


def holds(windows: Windows, rule: AlertRule, incident: Incident) -> bool:
    environment = incident.environment
    if not rule.holdable or environment is None:
        return False
    return any(e == environment.pk or p == environment.project_id for e, p in windows)


def held_last_failure(past: Ended, rule: AlertRule, incident: Incident) -> bool:
    """Whether the newest failure lies before the end of a window that held it: nothing says yet
    that it goes on after the planned work."""
    return holds([(e, p) for e, p, end in past if incident.last_seen_at < end], rule, incident)
