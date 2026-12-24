from django.conf import settings
from django.db import models


class RecoveryKey(models.Model):
    """That a recovery key exists, and never the key: only the process of a backup job has it."""

    fingerprint = models.CharField(max_length=16, unique=True)
    # Its place in `SHISO_RECOVERY_KEY`, 0 is the newest; empty: no longer there.
    position = models.PositiveSmallIntegerField(null=True)
    first_seen = models.DateTimeField(auto_now_add=True)
    # The person who has shown that the recovery kit with this key is kept somewhere.
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    confirmed_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return self.fingerprint
