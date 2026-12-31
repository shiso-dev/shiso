from django.conf import settings
from django.db import models

from base.tenancy.models import Environment, Project


class AlertMute(models.Model):
    """A person stops receiving the alerts of one environment or project."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    environment = models.ForeignKey(
        Environment, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(environment__isnull=False, project__isnull=True)
                | models.Q(environment__isnull=True, project__isnull=False),
                name="alertmute_one_scope",
            ),
            models.UniqueConstraint(
                fields=["user", "environment"],
                condition=models.Q(environment__isnull=False),
                name="alertmute_user_environment_uniq",
                violation_error_message="You already muted this.",
            ),
            models.UniqueConstraint(
                fields=["user", "project"],
                condition=models.Q(project__isnull=False),
                name="alertmute_user_project_uniq",
                violation_error_message="You already muted this.",
            ),
        ]
