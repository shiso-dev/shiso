"""The life of an incident (Q17): N failed verdicts in a row open one, a repeat joins it, M good
ones in a row recover it. Acknowledge stops the messages and keeps it open."""

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from base.accounts.models import User
from base.audit import services as audit
from base.tracking import track
from monitoring.maintenance import Ended, Windows, held_last_failure, holds
from monitoring.models import AlertRule, Incident
from monitoring.models.incident import ACTIVE
from monitoring.readings import FAILED, GOOD, Subject, has_next_measurement

NOT_OPEN = "Only an open incident can be acknowledged."


def subject_text(rule: AlertRule, subject: Subject) -> str:
    """Fixed wording with names and numbers: never a log line."""
    return f"{subject.name}: {rule.label}" + (f" ({subject.detail})" if subject.detail else "")


@transaction.atomic  # the save and its `track` are one transaction, or the commit names no person
def settle(
    rule: AlertRule,
    subject: Subject,
    minutes: list[datetime],
    verdicts: list[str],
    current: Incident | None,
    now: datetime,
    windows: Windows,
) -> tuple[Incident | None, bool]:
    """Apply one pass of verdicts. Returns the incident (None if there is none) and whether it
    recovered in this pass. Writes only when something changed."""
    failed = [m for m, v in zip(minutes, verdicts, strict=True) if v == FAILED]
    if current is None:
        recent = verdicts[-rule.failed_samples :]
        if len(recent) < rule.failed_samples or any(v != FAILED for v in recent):
            return None, False
        incident = Incident(
            rule=rule,
            environment=subject.environment,
            host=subject.host,
            severity=rule.severity,
            subject=subject_text(rule, subject),
            count=rule.failed_samples,
            opened_at=minutes[-rule.failed_samples],
            last_seen_at=failed[-1],
        )
        incident.during_maintenance = holds(windows, rule, incident)
        incident.save()
        track(incident, None)
        return incident, False
    changed = False
    if new := [m for m in failed if m > current.last_seen_at]:
        current.count += len(new)
        current.last_seen_at = new[-1]
        changed = True
    recent = verdicts[-rule.good_samples :]
    recovered = len(recent) == rule.good_samples and all(v == GOOD for v in recent)
    if recovered:
        current.state, current.recovered_at, changed = Incident.State.RECOVERED, now, True
    if changed:
        current.save()
        track(current, None)
    return current, recovered


def due(
    incident: Incident, now: datetime, interval: timedelta, windows: Windows, past: Ended
) -> str | None:
    """The message an open, unacknowledged incident owes now: its first, or a reminder counted
    from the last send. Nothing while a maintenance window holds it, and no first message after
    one (`past`) until a measurement says that it still fails."""
    if incident.state != Incident.State.OPEN or holds(windows, incident.rule, incident):
        return None
    if incident.last_sent_at is None:
        rule = incident.rule
        waits = has_next_measurement(rule) and held_last_failure(past, rule, incident)
        return None if waits else "opened"
    return "reminder" if now - incident.last_sent_at >= interval else None


def acknowledge(user: User, incident: Incident, note: str) -> Incident:
    incident.state = Incident.State.ACKNOWLEDGED
    incident.acknowledged_by, incident.acknowledged_at = user, timezone.now()
    incident.acknowledged_note = note
    incident.save(
        update_fields=["state", "acknowledged_by", "acknowledged_at", "acknowledged_note"]
    )
    track(incident, user)
    audit.record(
        user,
        "monitoring.incident_acknowledged",
        incident,
        detail={"event_type": incident.rule.event_type, "subject": incident.subject},
    )
    return incident


def is_active(incident: Incident) -> bool:
    return incident.state in ACTIVE
