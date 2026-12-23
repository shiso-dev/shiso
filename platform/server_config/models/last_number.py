from django.db import models

from base.tenancy.models import Environment


class LastNumber(models.Model):
    """The number of the last order signed for an environment, whatever its kind. A server refuses
    a number that is not higher than the last one it accepted."""

    environment = models.OneToOneField(Environment, on_delete=models.CASCADE, related_name="+")
    number = models.BigIntegerField()

    def __str__(self) -> str:
        return f"{self.environment_id}: {self.number}"
