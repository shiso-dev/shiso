from datetime import datetime, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from base.configuration.values import settings_value
from fleet.agents.models.agent import Agent
from fleet.agents.models.host import Host


def _token_expiry() -> datetime:
    return timezone.now() + timedelta(minutes=int(settings_value("fleet.enrollment_link_minutes")))


class EnrollmentToken(models.Model):
    """Single use, bound to one host. `public_key` and `machine_id` record what
    consumed it, so a repeat of the identical enrolment (lost response) can be answered again."""

    pruned_when_unusable = True  # `prune_expired_rows` deletes it 30 days after it stops (0178)

    host = models.ForeignKey(Host, on_delete=models.PROTECT, related_name="tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=_token_expiry)
    used_at = models.DateTimeField(null=True, blank=True)
    # One token yields at most one agent: the one-to-one is the database's single-use guarantee.
    agent = models.OneToOneField(
        Agent, null=True, blank=True, on_delete=models.PROTECT, related_name="enrollment_token"
    )
    public_key = models.CharField(max_length=44, blank=True)
    machine_id = models.CharField(max_length=32, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="enrollmenttoken_used_iff_agent",
                condition=models.Q(used_at__isnull=True, agent__isnull=True)
                | models.Q(used_at__isnull=False, agent__isnull=False),
            )
        ]
