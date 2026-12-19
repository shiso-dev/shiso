from django.db import models

from base.tenancy.models import Environment

SLOTS = 3  # probes per environment in layout 1 (the 30-value cap of one sample)


class ProbeSlot(models.Model):
    """A probe id gets a stable slot on its environment the first time it appears. Stored, never
    reused, never changed: the slot is where the probe's values sit in the environment's array."""

    environment = models.ForeignKey(Environment, on_delete=models.CASCADE, related_name="+")
    probe_id = models.CharField(max_length=40)
    slot = models.SmallIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["environment", "probe_id"], name="probeslot_id_uniq"),
            models.UniqueConstraint(fields=["environment", "slot"], name="probeslot_slot_uniq"),
            models.CheckConstraint(
                condition=models.Q(slot__gte=0, slot__lt=SLOTS), name="probeslot_slot_range"
            ),
        ]
