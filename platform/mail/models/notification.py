from django.conf import settings
from django.db import models

from mail.models.person_settings import Channel


class Notification(models.Model):
    """One person told about one message, by the bell or by email. Written with the message; a read
    one is pruned `mail.notification_retention_days` after it was read."""

    status_look = {
        "state": {
            "unread": ("info", "bell", "Unread"),
            "read": ("neutral", "check", "Read"),
        }
    }

    message = models.ForeignKey("mail.Message", on_delete=models.CASCADE)
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    channel = models.CharField(max_length=5, choices=Channel.choices)
    read_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["message", "person"], name="mail_one_notification")
        ]
