from django.conf import settings
from django.db import models
from django.utils import timezone

from base.tenancy.models import Client


class AuditEvent(models.Model):
    """One append-only fact. Written only through `base.audit.services.record`, which redacts
    `detail`.

    Append-only is enforced by PostgreSQL: the runtime role has no UPDATE/DELETE/TRUNCATE here
    (see migration 0001).
    """

    class Outcome(models.TextChoices):
        SUCCESS = "success"
        DENIED = "denied"
        FAILED = "failed"

    status_look = {
        "outcome": {
            "success": ("success", "check"),
            "denied": ("warning", "warning"),
            "failed": ("danger", "cross"),
        }
    }

    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    # Null for system actions (e.g. the setup_admin command).
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    action = models.SlugField(max_length=64)  # e.g. grant.created
    target_type = models.CharField(max_length=64, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    # No database constraint and no cascade: audit rows are never rewritten, so a deleted client
    # leaves its id on old rows (decision 0176 Q3). Rows name their target by type and id.
    client = models.ForeignKey(
        Client,
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    outcome = models.CharField(max_length=10, choices=Outcome.choices, default=Outcome.SUCCESS)
    correlation_id = models.CharField(max_length=64, blank=True)
    policy_revision = models.CharField(max_length=64, blank=True)
    detail = models.JSONField(default=dict, blank=True)
