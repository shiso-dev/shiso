from django.db import models


class TrackingValue(models.Model):
    """One changed field of a tracking message: old and new value as they were written. A link is
    the related record's id; a long text field keeps no values."""

    message = models.ForeignKey("mail.Message", on_delete=models.CASCADE)
    field = models.CharField(max_length=100)
    field_type = models.CharField(max_length=20)
    old = models.JSONField(null=True)
    new = models.JSONField(null=True)
