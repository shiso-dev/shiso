from django.db import models


class AuditEventType(models.Model):
    """One kind of audit event and the detail keys the trail keeps for it (decision 0163): a
    module lists its own in its data files, and redaction reads them."""

    natural_key_fields = ("action",)

    action = models.CharField(max_length=100, unique=True)
    detail_keys = models.JSONField(default=list, blank=True)

    def __str__(self) -> str:
        return self.action
