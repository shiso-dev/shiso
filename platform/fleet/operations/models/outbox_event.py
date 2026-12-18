from django.db import models
from django.utils import timezone

from fleet.operations.models.operation import Operation


class OutboxEvent(models.Model):
    """A message for Temporal, committed in the same transaction as the change that needs it.

    `payload` carries IDs only (never arguments or secrets). The dispatcher
    (`fleet.operations.dispatch`) sets `delivered_at` after Temporal acknowledges, so a crash
    leaves the row undelivered and the next attempt re-resolves the same workflow ID.
    """

    class Kind(models.TextChoices):
        START_WORKFLOW = "start_workflow"
        APPROVAL_SIGNAL = "approval_signal"
        CANCEL_SIGNAL = "cancel_signal"

    kind = models.CharField(max_length=32, choices=Kind.choices)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="outbox_events")
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True)  # scrubbed; kept after delivery
    note = models.CharField(max_length=200, blank=True)  # why a delivery was resolved, not sent
    next_attempt_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [
            models.Index(
                fields=["next_attempt_at", "id"],
                condition=models.Q(delivered_at__isnull=True),
                name="outbox_undelivered_idx",
            )
        ]
