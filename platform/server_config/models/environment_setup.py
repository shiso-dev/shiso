from django.db import models
from django.utils import timezone

from base.tenancy.models import Environment
from fleet.agents.models import Host


class EnvironmentSetup(models.Model):
    """One part of an environment on its server, as the setup job last answered. The operations
    that say it are pruned (`fleet.operations.retention`), so this is what the environment's page
    reads. Nothing the server worded is kept here."""

    environment = models.ForeignKey(Environment, on_delete=models.CASCADE, related_name="+")
    part = models.CharField(max_length=32)
    database_number = models.PositiveBigIntegerField(default=0)  # 0: the part has no database
    database = models.CharField(max_length=63, blank=True)
    host = models.ForeignKey(Host, on_delete=models.CASCADE, related_name="+")
    unit = models.CharField(max_length=255)
    environment_kind = models.CharField(max_length=16)
    # the two ticks belong to the service: the same on every row of one unit
    control = models.BooleanField(default=False)
    read_logs = models.BooleanField(default=False)
    set_up = models.BooleanField(default=False)
    refused = models.BooleanField(default=False)
    others = models.PositiveIntegerField(null=True, blank=True)
    seen_at = models.DateTimeField(default=timezone.now)  # when the server last said it stands

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["environment", "part", "database_number"],
                name="one_setup_of_one_part_of_an_environment",
            )
        ]

    def __str__(self) -> str:
        return f"{self.environment_id}: {self.part} {self.database}".strip()
