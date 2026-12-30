from django.conf import settings
from django.db import models

from monitoring.models.alert_recipient import AlertRecipient
from monitoring.models.channel import Channel
from monitoring.models.incident import Incident


class Delivery(models.Model):
    """One message to one recipient over one channel: the log and the queue in one table. The row is
    written in the incident's own transaction; `delivery.send_due` sends it later. `attempts` is
    raised BEFORE the send, so a worker that dies mid-send leaves a count, never a silent send."""

    status_look = {
        "state": {
            "queued": ("neutral", "clock"),
            "sent": ("success", "check"),
            "failed": ("warning", "warning"),
            "gave_up": ("danger", "cross"),
            "skipped": ("neutral", "cross"),
        }
    }

    class State(models.TextChoices):
        QUEUED = "queued"
        SENT = "sent"
        FAILED = "failed"
        GAVE_UP = "gave_up", "Gave up"
        SKIPPED = "skipped"  # its channel was switched off: not tried, not left queued

    class MessageKind(models.TextChoices):
        OPENED = "opened"
        REMINDER = "reminder"
        RECOVERED = "recovered"

    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name="+")
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="+")
    message_kind = models.CharField(max_length=10, choices=MessageKind.choices)
    recipient_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    recipient = models.ForeignKey(
        AlertRecipient, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    state = models.CharField(max_length=10, choices=State.choices, default=State.QUEUED)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    # an email's row in the queue of `base.mail_server`, from its first attempt on
    mail = models.ForeignKey(
        "mail_server.OutgoingMail",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["state", "next_attempt_at"], name="delivery_due")]
