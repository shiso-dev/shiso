"""One pass of the alert rules (every 60 s, run by `monitoring_evaluate`). It judges the complete
minutes before `now`'s own minute (servers: their latest measurements, `readings.measurements`),
opens, joins and recovers incidents, then sends what is due. A message that cannot be sent never
stops the pass."""

import logging
from datetime import datetime, timedelta

from base.configuration.values import settings_value
from monitoring import dispatch, incidents, maintenance, readings
from monitoring.models import AlertRule, Incident
from monitoring.models.incident import ACTIVE

log = logging.getLogger(__name__)
MINUTE = timedelta(minutes=1)


def tell(incident: Incident, kind: str, now: datetime) -> None:
    try:
        dispatch.dispatch(incident, kind)
    except Exception:
        log.exception("alert %s for incident %s could not be dispatched", kind, incident.pk)
    if kind != "recovered":  # reminders count from the last send, whether or not it got through
        incident.last_sent_at = now
        incident.save(update_fields=["last_sent_at"])


def evaluate(now: datetime) -> int:
    """Returns how many subjects were judged."""
    last = now.replace(second=0, microsecond=0) - MINUTE
    windows = maintenance.active(now)
    interval = timedelta(hours=int(settings_value("monitoring.reminder_interval_hours")))
    active = {
        (i.rule_id, *(i.environment_id, i.host_id)): i
        for i in Incident.objects.filter(state__in=ACTIVE).select_related(
            "rule", "environment", "host"
        )
    }
    memo: readings.Memo = {}
    recovered: list[Incident] = []
    judged = 0
    rules = list(AlertRule.objects.all())
    for rule in rules:
        span = max(rule.failed_samples, rule.good_samples)
        minutes = [last - k * MINUTE for k in reversed(range(span))]
        own = [i for (rule_id, *_), i in active.items() if rule_id == rule.pk]
        for subject, moments, verdicts in readings.judge(rule, minutes, own, memo):
            judged += 1
            key = (rule.pk, *subject.key)
            incident, done = incidents.settle(
                rule, subject, moments, verdicts, active.get(key), now, windows
            )
            if incident is None:
                continue
            incident.rule = rule
            if done:
                active.pop(key, None)
                recovered.append(incident)
            else:
                active[key] = incident
    for incident in recovered:  # announced only if the first message went out
        if incident.last_sent_at is not None and not maintenance.holds(
            windows, incident.rule, incident
        ):
            tell(incident, "recovered", now)
    past = maintenance.ended(now - readings.recovery_time(rules, last, memo), now)
    for incident in list(active.values()):
        if kind := incidents.due(incident, now, interval, windows, past):
            tell(incident, kind, now)
    return judged
