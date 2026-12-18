import uuid

from django.db import models

from fleet.agents.models.host import Host


class Agent(models.Model):
    """One agent identity. Its id is the signature key ID; it has exactly one active public key."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    host = models.ForeignKey(Host, on_delete=models.PROTECT, related_name="agents")
    public_key = models.CharField(max_length=44)  # raw Ed25519 key, standard Base64
    agent_version = models.CharField(max_length=64)
    protocol_min = models.PositiveIntegerField()
    protocol_max = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(null=True, blank=True)  # any authenticated request
    clock_skew_ms = models.BigIntegerField(default=0)  # server minus agent clock, last heartbeat
    wrong_host = models.BooleanField(default=False)  # last heartbeat carried another machine id
    unfinished = models.JSONField(default=list, blank=True)  # informational, from the heartbeat
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["host"],
                condition=models.Q(revoked_at__isnull=True),
                name="agent_one_active_per_host",
            ),
            models.UniqueConstraint(
                fields=["public_key"],
                condition=models.Q(revoked_at__isnull=True),
                name="agent_active_public_key_uniq",
            ),
            models.CheckConstraint(
                name="agent_protocol_range",
                condition=models.Q(protocol_min__lte=models.F("protocol_max")),
            ),
        ]

    def probe_list(self) -> list[dict[str, str]]:
        """The probes this agent is asked to run, as the heartbeat reply carries them
        (heartbeat-response.json). Core has none; `monitoring` extends it (decision 0163)."""
        return []
