"""What monitoring adds to the models of the modules it depends on (decision 0163)."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from django.db.models import OuterRef, QuerySet, Subquery
from django.http import Http404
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


def _panel(subject: str, allowed: bool, sources: list[Any]) -> dict[str, Any]:
    return {"allowed": allowed, "subject": subject, "sources": [s.shown() for s in sources]}


AGENT_TOO_OLD = (
    "Update the agent on this server: until then only administrators can read the web proxy's log."
)


def _environment_panels(records: Sequence[Any], request: Request) -> dict[Any, Any]:
    """What the Logs tab needs: who may open it and which sources it offers. The check is the
    relay's own, so the tab and the route can not disagree."""
    from monitoring.logs import relay
    from monitoring.logs import sources as log_sources

    out: dict[Any, Any] = {}
    for record in records:
        subject = f"environment:{record.pk}"
        try:
            found = relay.authorize(request.user, "environment", record.pk)
            sources = relay.sources_of(request.user, found)
        except Http404:
            out[record.pk] = _panel(subject, False, [])
        else:
            out[record.pk] = _panel(subject, True, sources)
            if log_sources.agent_too_old(found.host_id):
                out[record.pk]["notice"] = AGENT_TOO_OLD
    return out


def _host_panels(records: Sequence[Any], request: Request) -> dict[Any, Any]:
    """Servers belong to no client: one administrator check answers for the whole page."""
    from monitoring.logs import relay, sources

    pks = [r.pk for r in records]
    allowed = relay.can_view_hosts(request.user, pks)
    found = sources.for_hosts(pks) if allowed else {}
    return {pk: _panel(f"host:{pk}", allowed, found.get(pk, [])) for pk in pks}


LOGS_SCHEMA = {"type": "object"}


class EnvironmentLogs(Extends):
    _inherit = "tenancy.Environment"

    @computed(schema={"type": "boolean"}, detail_only=True)
    def can_view_logs(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The Logs tab is hidden from whoever the relay would refuse."""
        panels = _environment_panels(records, request)
        return {pk: p["allowed"] for pk, p in panels.items()}

    @computed(schema=LOGS_SCHEMA, detail_only=True)
    def logs(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        return _environment_panels(records, request)


# Not detail_only: the Host list and detail share one serializer, which skips such a field.
class HostLogs(Extends):
    _inherit = "agents.Host"

    @computed(schema={"type": "boolean"})
    def can_view_logs(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        return {pk: p["allowed"] for pk, p in _host_panels(records, request).items()}

    @computed(schema=LOGS_SCHEMA)
    def logs(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        return _host_panels(records, request)


class IncidentThread(MailThread):
    _inherit = "monitoring.Incident"
    tracked_fields = ("state", "severity", "acknowledged_by", "acknowledged_note")

    def track_subtype(self, changed: set[str]) -> str:
        if "state" in changed:
            return "monitoring.incident.state"
        return super().track_subtype(changed)
