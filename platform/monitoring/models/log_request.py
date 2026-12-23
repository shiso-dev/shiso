from django.conf import settings
from django.db import models

from fleet.agents.models import Agent


class LogRequest(models.Model):
    """One log read waiting for its agent. It holds only the parameters of
    the read (source, range, filter), never a line. The agent's poll marks it claimed and clears
    the parameters; the row stays until the reply arrives, the person gives up, or `expires_at`,
    so a reply is accepted only for a request that was claimed, once, and the rows count the reads
    still waiting on a server and for a person."""

    request_id = models.CharField(max_length=16, unique=True)
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="+")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    params = models.JSONField()
    claimed_at = models.DateTimeField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    pruned_when_unusable = True  # `prune_expired_rows` deletes it 30 days after it stops (0178)
