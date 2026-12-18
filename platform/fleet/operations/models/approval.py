from datetime import datetime, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from base.configuration.values import settings_value
from fleet.operations.models.operation import Operation
from fleet.operations.models.plan_revision import PlanRevision


def approval_lifetime() -> timedelta:
    return timedelta(hours=int(settings_value("fleet.approval_valid_hours")))


def _default_approval_expiry() -> datetime:
    return timezone.now() + approval_lifetime()


class Approval(models.Model):
    """An approver's explicit yes to one exact plan revision.

    Stored facts only; whether it still counts is decided live by `approvals.approval_is_valid`
    (not invalidated, not expired, still the latest revision, approver still authorised).
    """

    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="approvals")
    plan_revision = models.ForeignKey(PlanRevision, on_delete=models.PROTECT, related_name="+")
    plan_digest = models.CharField(max_length=64)  # copied from the revision when approved
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approved_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(default=_default_approval_expiry)
    invalidated_at = models.DateTimeField(null=True, blank=True)
    invalidation_reason = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["approved_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["operation", "plan_revision", "approver"],
                condition=models.Q(invalidated_at__isnull=True),
                name="approval_one_live_uniq",
            )
        ]
