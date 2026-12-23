"""What monitoring adds to the models of the modules it depends on (decision 0163)."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from django.db.models import OuterRef, QuerySet, Subquery
from django.utils import timezone
from rest_framework.request import Request

from base.accounts.list_permissions import list_view
from base.inheritance import Extends, computed
from base.tenancy.models import Environment
from fleet.agents.models import Agent, Host
from mail.thread import MailThread
from monitoring import health, ingest, probes
from monitoring.incident_api import IncidentViewSet
from monitoring.models import ProbeSlot, Sample
from monitoring.models.metric import SubjectKind


class AgentMonitoring(Extends):
    _inherit = "agents.Agent"

    def on_samples(self, samples: list[dict[str, Any]], received_at: datetime) -> None:
        """Count them (fleet), then store them as one array row per subject per minute."""
        super().on_samples(samples, received_at)  # type: ignore[misc]
        ingest.store(self, samples, received_at)  # type: ignore[arg-type]

    def probe_list(self) -> list[dict[str, str]]:
        return [*super().probe_list(), *probes.probe_list(self)]  # type: ignore[misc,arg-type]

    @classmethod
    def with_last_sample(cls, agents: QuerySet[Agent]) -> QuerySet[Agent]:
        since = timezone.now() - health.LOOKBACK
        newest = Sample.objects.filter(
            subject_kind=SubjectKind.HOST, subject_id=OuterRef("pk"), received_at__gte=since
        ).order_by("-received_at")
        agents = super().with_last_sample(agents)  # type: ignore[misc]
        return agents.annotate(last_sample=Subquery(newest.values("received_at")[:1]))


class EnvironmentMonitoring(Extends):
    _inherit = "tenancy.Environment"

    @computed(schema={"type": "boolean"}, detail_only=True)
    def probed(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """Whether a probe reports for the environment; the Health tab is hidden until one does."""
        probed = set(
            ProbeSlot.objects.filter(environment__in=records).values_list(
                "environment_id", flat=True
            )
        )
        return {env.pk: env.pk in probed for env in records}

    @computed(schema=health.SCHEMA, detail_only=True)
    def health(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """Process, endpoint and business layers, the server's values, the agent connection."""
        return health.for_environments(records)


class HostMonitoring(Extends):
    _inherit = "agents.Host"

    # Not detail_only: the Host's list and detail share one serializer, which skips such a field.
    @computed(schema=health.SCHEMA)
    def health(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        """The agent connection, the server's values and its clock skew."""
        return health.for_hosts(records)


class ClientMonitoring(Extends):
    _inherit = "tenancy.Client"

    @classmethod
    def attention_count(cls, records: Sequence[Any], request: Request) -> dict[int, int]:
        """Open, unacknowledged incidents, by their environment's client."""
        counts: dict[int, int] = super().attention_count(records, request)  # type: ignore[misc]
        if view := list_view(request, IncidentViewSet):
            for client in (
                view.get_queryset()
                .filter(state="open")
                .values_list("environment__client_id", flat=True)
            ):
                if client in counts:
                    counts[client] += 1
        return counts


class IncidentThread(MailThread):
    _inherit = "monitoring.Incident"
    tracked_fields = ("state", "severity", "acknowledged_by", "acknowledged_note")
