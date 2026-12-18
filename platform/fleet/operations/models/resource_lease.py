from django.db import models

from fleet.operations.models.operation import Operation


class ResourceLease(models.Model):
    resource = models.CharField(max_length=160)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="leases")
    generation = models.BigIntegerField()
    acquired_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    released_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            # The database, not the service, guarantees two operations cannot hold one resource.
            models.UniqueConstraint(
                fields=["resource"],
                condition=models.Q(released_at__isnull=True),
                name="resourcelease_one_unreleased",
            ),
            models.UniqueConstraint(
                fields=["resource", "generation"], name="resourcelease_generation_uniq"
            ),
        ]
