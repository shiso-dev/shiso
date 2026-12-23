from django.conf import settings
from django.db import models


class Channel(models.TextChoices):
    BELL = "bell", "In SHISO"
    EMAIL = "email", "By email"


class PersonSettings(models.Model):
    """How a person wants to be told (Odoo's `res.users.notification_type`). No row: in SHISO."""

    person = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    notification = models.CharField(max_length=5, choices=Channel.choices, default=Channel.BELL)
