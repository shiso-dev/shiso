from django.conf import settings
from django.db import models
from django.utils import timezone


class ServerError(models.Model):
    """One unhandled 500 (decision 0132). The primary key is the random error ID shown to the
    person; the row holds only scrubbed text. Written by `shiso.server_errors` over its own
    connection; the runtime role has INSERT and SELECT only (see the migration)."""

    error_id = models.CharField(max_length=32, primary_key=True)
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    method = models.CharField(max_length=16)
    path = models.CharField(max_length=500)
    status = models.PositiveSmallIntegerField(default=500)
    version = models.CharField(max_length=32)
    exception_type = models.CharField(max_length=200)
    message = models.TextField()
    traceback = models.TextField()
