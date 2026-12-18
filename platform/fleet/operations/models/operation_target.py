from django.db import models

from base.tenancy.models import Client, Environment, Project
from fleet.operations.models.operation import Operation


class OperationTarget(models.Model):
    """One row per entry of `Operation.targets`, so visibility can be queried in SQL."""

    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="target_rows")
    target_client = models.ForeignKey(Client, null=True, on_delete=models.PROTECT, related_name="+")
    target_project = models.ForeignKey(
        Project, null=True, on_delete=models.PROTECT, related_name="+"
    )
    target_environment = models.ForeignKey(
        Environment, null=True, on_delete=models.PROTECT, related_name="+"
    )
    # A host belongs to no client (partner-level infrastructure). `agents` is above this layer, so
    # the model is named by string; its migration dependency is the only link.
    target_host = models.ForeignKey(
        "agents.Host", null=True, on_delete=models.PROTECT, related_name="+"
    )
    client = models.ForeignKey(  # owner client; none for a host
        Client, null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="operationtarget_exactly_one_target",
                condition=(
                    models.Q(target_client__isnull=False, client__isnull=False)
                    & models.Q(target_project=None, target_environment=None, target_host=None)
                    | models.Q(target_project__isnull=False, client__isnull=False)
                    & models.Q(target_client=None, target_environment=None, target_host=None)
                    | models.Q(target_environment__isnull=False, client__isnull=False)
                    & models.Q(target_client=None, target_project=None, target_host=None)
                    | models.Q(target_host__isnull=False, client=None)
                    & models.Q(target_client=None, target_project=None, target_environment=None)
                ),
            )
        ]
