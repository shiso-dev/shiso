from django.db import models


class ResourceFence(models.Model):
    """One row per resource; `generation` only ever goes up and is never reused.

    The row doubles as the lock that serialises acquisition (see `fleet.operations.leases`).
    """

    resource = models.CharField(max_length=160, unique=True)  # "<type>:<id>"
    generation = models.BigIntegerField(default=0)
    # Set when a lease expired: the old holder's effect is unknown until an administrator says so.
    needs_reconciliation = models.BooleanField(default=False)
    reconciliation_reason = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
