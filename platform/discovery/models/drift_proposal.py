from django.db import models

from discovery.models.resource import Resource
from discovery.models.scan import Scan


class DriftProposal(models.Model):
    class State(models.TextChoices):
        OPEN = "open"
        ACCEPTED = "accepted"
        REJECTED = "rejected"

    resource = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name="proposals")
    # None once the proposal is settled and its scan has been pruned (0178 point 3)
    scan = models.ForeignKey(Scan, null=True, on_delete=models.PROTECT, related_name="+")
    changes = models.JSONField()  # {"<attribute>": {"from": old, "to": new}}
    state = models.CharField(max_length=10, choices=State.choices, default=State.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
