from typing import Any

from django.db import models

from fleet.operations.models.operation import Operation


class PlanRevision(models.Model):
    """Immutable: `save` refuses updates; PostgreSQL denies UPDATE/DELETE to the runtime role."""

    operation = models.ForeignKey(
        Operation, on_delete=models.PROTECT, related_name="plan_revisions"
    )
    number = models.PositiveIntegerField()
    content = models.JSONField()  # {"targets", "arguments", "effects"}
    digest = models.CharField(max_length=64)  # SHA-256 hex of the canonical content
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["operation", "number"], name="planrevision_number_uniq")
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise RuntimeError("A plan revision is immutable.")
        super().save(*args, **kwargs)
