from django.conf import settings
from django.db import models

from base.tenancy.models import Environment
from base.tracking import Trackable
from fleet.agents.models import Host
from monitoring.models.alert_rule import AlertRule

ACTIVE = ("open", "acknowledged")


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
