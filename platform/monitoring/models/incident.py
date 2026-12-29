from django.conf import settings
from django.db import models
from django.db.models import BigIntegerField, Case, F, Func, Value, When

from base.tenancy.models import Environment
from base.tracking import Trackable
from fleet.agents.models import Host
from monitoring.models.alert_rule import AlertRule

ACTIVE = ("open", "acknowledged")


def worst_first() -> models.Expression:
    """The one order of incidents, ascending: active before recovered, then the most severe, then
    the newest. One number, so that a page of the list can start after it."""
    ranks = list(AlertRule.Severity.values)[::-1]
    severity = Case(*[When(severity=s, then=Value(i)) for i, s in enumerate(ranks)])
    over = Case(When(state__in=ACTIVE, then=Value(0)), default=Value(len(ranks)))
    # minus a fixed moment, because the database stores only what does not hang on its time zone
    opened = Func(
        F("opened_at"),
        template="(EXTRACT(EPOCH FROM (%(expressions)s - TIMESTAMPTZ '1970-01-01 00:00:00+00'))"
        " * 1000000)::bigint",
    )
    step = Value(10**17, BigIntegerField())  # wider than any moment in microseconds
    return models.ExpressionWrapper(
        (over + severity) * step - opened, output_field=BigIntegerField()
    )


class Incident(Trackable, models.Model):
    """What went wrong, once: a repeat joins the open one (`count`, `last_seen_at`). A server or
    platform incident has no environment; a platform one has no server either. The text of
    `subject` is fixed wording with names and numbers, never a log line."""

    class State(models.TextChoices):
        OPEN = "open"
        ACKNOWLEDGED = "acknowledged"
        RECOVERED = "recovered"

    status_look = {
        "severity": AlertRule.SEVERITY_LOOK,
        "state": {
            "open": ("danger", "warning"),
            "acknowledged": ("warning", "clock"),
            "recovered": ("success", "check"),
        },
    }

    rule = models.ForeignKey(AlertRule, on_delete=models.PROTECT, related_name="+")
    environment = models.ForeignKey(
        Environment, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    host = models.ForeignKey(
        Host, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    state = models.CharField(max_length=12, choices=State.choices, default=State.OPEN)
    severity = models.CharField(max_length=10, choices=AlertRule.Severity.choices)
    subject = models.CharField(max_length=300)
    count = models.PositiveIntegerField(default=1)
    opened_at = models.DateTimeField()
    last_seen_at = models.DateTimeField()  # the minute of the newest failed sample
    last_sent_at = models.DateTimeField(null=True, blank=True)  # reminders count from here
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_note = models.TextField(blank=True)
    recovered_at = models.DateTimeField(null=True, blank=True)
    during_maintenance = models.BooleanField(default=False)
    worst = models.GeneratedField(
        expression=worst_first(), output_field=BigIntegerField(), db_persist=True
    )

    class Meta:
        constraints = [  # one active incident per subject and rule; NULLs are distinct, so three
            models.UniqueConstraint(
                fields=["environment", "rule"],
                condition=models.Q(state__in=ACTIVE, environment__isnull=False),
                name="incident_one_active_per_environment",
            ),
            models.UniqueConstraint(
                fields=["host", "rule"],
                condition=models.Q(state__in=ACTIVE, host__isnull=False),
                name="incident_one_active_per_host",
            ),
            models.UniqueConstraint(
                fields=["rule"],
                condition=models.Q(state__in=ACTIVE, environment__isnull=True, host__isnull=True),
                name="incident_one_active_per_platform_rule",
            ),
        ]

    def __str__(self) -> str:
        return self.subject
