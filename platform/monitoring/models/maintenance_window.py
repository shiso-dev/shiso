from django.conf import settings
from django.db import models

from base.tenancy.models import Environment, Project


class MaintenanceWindow(models.Model):
    """Planned work on an environment or a project: inside it, the alerts of that scope are
    recorded and not sent. Times are stored in UTC; windows may overlap (the union holds)."""

    environment = models.ForeignKey(
        Environment, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    reason = models.CharField(max_length=200)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(environment__isnull=False, project__isnull=True)
                | models.Q(environment__isnull=True, project__isnull=False),
                name="maintenancewindow_one_scope",
            ),
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="maintenancewindow_ends_after_start",
            ),
        ]
