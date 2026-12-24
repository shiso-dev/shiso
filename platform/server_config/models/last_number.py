from django.db import models

from base.tenancy.models import Environment
from fleet.agents.models import Host


class LastNumber(models.Model):
    """The number of the last order signed for an environment, whatever its kind, or for a service
    of a whole server. A server refuses a number not higher than the last one it accepted."""

    environment = models.OneToOneField(
        Environment, on_delete=models.CASCADE, related_name="+", null=True, blank=True
    )
    server = models.OneToOneField(
        Host, on_delete=models.CASCADE, related_name="+", null=True, blank=True
    )
    number = models.BigIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="last_number_of_one_environment_or_server",
                condition=models.Q(environment=None, server__isnull=False)
                | models.Q(environment__isnull=False, server=None),
            )
        ]

    def __str__(self) -> str:
        return f"{self.environment_id or f'server {self.server_id}'}: {self.number}"
