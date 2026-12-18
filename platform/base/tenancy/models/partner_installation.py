import uuid

from django.db import models


class PartnerInstallation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    # Single-row guarantee in the database: a unique column that can only ever hold True.
    singleton = models.BooleanField(default=True, unique=True, editable=False)

    natural_key_fields = ("singleton",)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(singleton=True), name="partnerinstallation_singleton_true"
            ),
        ]
