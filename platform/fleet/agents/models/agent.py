import uuid
from datetime import datetime
from typing import Any

from django.db import models
from django.utils import timezone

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
    key_set_at = models.DateTimeField(default=timezone.now)  # enrolment, or the latest renewal
    previous_public_key = models.CharField(max_length=44, blank=True, default="")
    # A request signed by `previous_public_key` arrived: a copy of the key, or of the server.
    replaced_key_used_at = models.DateTimeField(null=True, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)  # any authenticated request
    clock_skew_ms = models.BigIntegerField(default=0)  # server minus agent clock, last heartbeat
    wrong_host = models.BooleanField(default=False)  # last heartbeat carried another machine id
    unfinished = models.JSONField(default=list, blank=True)  # informational, from the heartbeat
    revoked_at = models.DateTimeField(null=True, blank=True)
    # The approval keys of the server's yes as the agent last said them: [] is no yes, null is that
    # it never said. For people to read; no order rests on it.
    server_keys = models.JSONField(null=True, blank=True)
    # since when it has said a yes; another key is not a new yes
    server_keys_since = models.DateTimeField(null=True, blank=True)
    # the date of the yes as the server said it: another one is a new yes. Never held against ours.
    server_yes_date = models.CharField(max_length=20, blank=True, db_default="")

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

    @classmethod
    def with_last_sample(cls, agents: models.QuerySet["Agent"]) -> models.QuerySet["Agent"]:
        """The agents with `last_sample`, the platform time of their newest sample. Core has none:
        `monitoring` overrides this (decision 0163), so a list costs no query of its own."""
        return agents

    def sample_interval(self) -> int:
        """Seconds between the agent's samples, as the heartbeat reply asks."""
        from fleet.agents.services import sample_interval

        return int(sample_interval().total_seconds())

    def on_samples(self, samples: list[dict[str, Any]], received_at: datetime) -> None:
        """The samples of one heartbeat, already checked against sample.json. Core only counts
        them; `monitoring` extends this to store them (decision 0163)."""
        from fleet.agents.services import count_samples

        count_samples(samples, received_at)

    @classmethod
    def approval_key(cls) -> str | None:
        """The key SHISO signs orders with. Core signs none: `server_config` overrides this."""
        return None

    def on_server_keys(self, before: list[str] | None) -> None:
        """A heartbeat said `server_keys`, which were `before` until then; often the same.
        `server_config` records the changes (decision 0163)."""

    def probe_list(self) -> list[dict[str, str]]:
        """The probes this agent is asked to run, as the heartbeat reply carries them
        (heartbeat-response.json). Core has none; `monitoring` extends it (decision 0163)."""
        return []
