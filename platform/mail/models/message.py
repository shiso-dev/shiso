from django.conf import settings
from django.db import models
from django.utils import timezone


class Message(models.Model):
    """One entry of a record's chatter: a message, a note or a tracked change. It lives as long
    as the record (deleted with it) and is never pruned by age (decision 0205)."""

    class Kind(models.TextChoices):
        MESSAGE = "message"
        NOTE = "note"
        TRACKING = "tracking"

    model = models.CharField(max_length=100)  # the record's model label, lowercase
    record_id = models.CharField(max_length=64)  # the record's primary key as text
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    # What followers choose to be told about; none for a note and a change nobody follows.
    subtype = models.ForeignKey(
        "mail.Subtype", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    body = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["model", "record_id", "created_at"])]
