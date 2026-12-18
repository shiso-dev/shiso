import uuid

from django.db import models


class PartnerInstallation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    # Single-row guarantee in the database: a unique column that can only ever hold True.
    singleton = models.BooleanField(default=True, unique=True, editable=False)
    # Automatic sign-out (decision 0123): administrators change both, within the bounds below.
    idle_timeout_minutes = models.PositiveSmallIntegerField(default=60)
    max_session_hours = models.PositiveSmallIntegerField(default=12)

    natural_key_fields = ("singleton",)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(singleton=True), name="partnerinstallation_singleton_true"
            ),
            models.CheckConstraint(
                condition=models.Q(idle_timeout_minutes__range=(5, 120)),
                name="partnerinstallation_idle_minutes_5_120",
            ),
            models.CheckConstraint(
                condition=models.Q(max_session_hours__range=(1, 24)),
                name="partnerinstallation_max_hours_1_24",
            ),
        ]
