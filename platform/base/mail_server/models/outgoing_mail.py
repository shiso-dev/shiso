from django.db import models


class OutgoingMail(models.Model):
    """One email in the queue (`base.mail_server.queue`), as Odoo's `mail.mail`, but with no
    subject, text or file: the module that asked writes those at each attempt."""

    class State(models.TextChoices):
        QUEUED = "queued"
        SENT = "sent"
        FAILED = "failed"
        GAVE_UP = "gave_up", "Gave up"
        SKIPPED = "skipped"

    WAITING = (State.QUEUED, State.FAILED)

    address = models.CharField(max_length=254)
    source = models.CharField(max_length=100, blank=True)  # blank: sent once, by its caller
    source_id = models.PositiveBigIntegerField(null=True, blank=True)
    # whose action asked for it, where the caller limits how many one person causes
    caused_by = models.PositiveBigIntegerField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField()  # the lower one goes first
    state = models.CharField(max_length=10, choices=State.choices, default=State.QUEUED)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)  # none once it stopped
    last_error = models.CharField(max_length=300, blank=True)
    message_id = models.CharField(max_length=255)  # the same on every attempt
    created_at = models.DateTimeField(auto_now_add=True)
    attempted_at = models.DateTimeField(null=True, blank=True, db_index=True)  # the last try
    stopped_at = models.DateTimeField(null=True, blank=True)  # sent, skipped or given up

    class Meta:
        indexes = [
            models.Index(
                fields=["priority", "next_attempt_at", "id"],
                condition=models.Q(state__in=("queued", "failed")),
                name="outgoing_mail_due",
            ),
            models.Index(fields=["source", "address", "attempted_at"], name="outgoing_mail_turn"),
            models.Index(
                fields=["caused_by", "created_at"],
                condition=models.Q(caused_by__isnull=False),
                name="outgoing_mail_caused",
            ),
        ]
