from django.conf import settings
from django.db import models


class Follower(models.Model):
    """A person who follows a record, with the subtypes they chose for it. It lives as long as
    the record; Clear history keeps it."""

    model = models.CharField(max_length=100)
    record_id = models.CharField(max_length=64)
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    subtypes = models.ManyToManyField("mail.Subtype", related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["model", "record_id", "person"], name="mail_one_follow")
        ]
