"""What monitoring adds to the models of the modules it depends on (decision 0163)."""

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from django.db.models import Exists, OuterRef, Q, QuerySet, Subquery
from django.http import Http404
from django.utils import timezone
from rest_framework.request import Request

from base.accounts.authority import (
    visible_environments,
    visible_projects,
)
from base.accounts.permission_keys import VIEW_INVENTORY
from base.accounts.scoping import authority_of
from base.inheritance import Extends, computed, once
from base.tenancy.models import Environment
from base.view_engine import access
from discovery import workspace
from fleet.agents.models import Agent, Host
from fleet.operations.models import Operation
from fleet.operations.read_api import display_name
from fleet.permission_keys import DISCOVER_HOSTS
from mail.thread import MailThread
from monitoring import environment_state, health, ingest, probes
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


STOPPED = {
    "type": "object",
    "nullable": True,
    "required": ["at", "by", "href"],
    "properties": {
        "at": {"type": "string", "format": "date-time"},
        "by": {"type": "string", "nullable": True},
        "href": {"type": "string", "nullable": True},
    },
}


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
        servers = authority_of(request).holds(DISCOVER_HOSTS, "all")
        ctx = authority_of(request, VIEW_INVENTORY, fresh_in_writes=True)
        return health.for_environments(records, servers=servers, ctx=ctx)

    @computed(schema=STOPPED, detail_only=True)
    def stopped_on_purpose(
        cls, records: Sequence[Environment], request: Request
    ) -> dict[Any, Any]:
        """By whom and when its Odoo was stopped; who only for who may read that operation."""
        states = environment_state.states(request, records)
        ids = [state.stop for state in states.values() if state.stop]
        ctx = authority_of(request, VIEW_INVENTORY, fresh_in_writes=True)
        found = Operation.objects.filter(pk__in=ids).select_related("principal")
        readable = access.load().scoped("operations.Operation", ctx).filter(pk__in=ids)
        seen = set(readable.values_list("pk", flat=True)) if ids else set()
        stops = {
            op.pk: {
                "at": (op.finished_at or op.created_at).isoformat(),
                "by": display_name(op.principal) if op.pk in seen else None,
                "href": f"/operations/{op.pk}" if op.pk in seen else None,
            }
            for op in found
        }
        return {pk: stops.get(state.stop) for pk, state in states.items()}


ALERT = {
    "type": "object",
    "nullable": True,
    "required": ["tone", "icon", "text", "href", "more", "tab"],
    "properties": {
        "tone": {"type": "string"},
        "icon": {"type": "string"},
        "text": {"type": "string"},
        "href": {"type": "string", "nullable": True},
        "more": {"type": "integer"},
        "tab": {"type": "string"},
    },
}


LOOK = {
    "type": "object",
    "nullable": True,
    "required": ["label", "tone", "icon"],
    "properties": {
        "label": {"type": "string"},
        "tone": {"type": "string"},
        "icon": {"type": "string"},
    },
}


class EnvironmentProblems(Extends):
    _inherit = "tenancy.Environment"
    status_look = {
        "health_status": {word: (tone, icon) for tone, icon, word in health.STATUS_LOOKS.values()}
        | {environment_state.NOT_MONITORED: ("neutral", "unknown")}
    }

    @computed(schema={"type": "string"})
    def health_status(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """Health's word, "Not monitored" where nobody watches. A problem's words stand in place of
        any word but a failed status."""
        return {pk: s.word for pk, s in environment_state.states(request, records).items()}

    @computed(schema=LOOK)
    def health_status_look(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        return {pk: s.look for pk, s in environment_state.states(request, records).items()}

    # whoever may not read incidents gets no column and no word of them
    @computed(
        schema={"type": "integer", "nullable": True},
        groups="view_inventory:assigned",
        search="with_open_incidents",
    )
    def open_incidents(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        found = environment_state.active_incidents(request, records)
        return {pk: len(rows) or None for pk, rows in found.items()}

    @classmethod
    def with_open_incidents(cls, request: Request) -> Q:
        # a server's incident has no environment, and "not among" a list with a null finds nothing
        found = environment_state.readable_active(request).filter(environment__isnull=False)
        return Q(pk__in=found.values("environment_id"))

    @classmethod
    def problems(cls, records: Sequence[Environment], request: Request) -> dict[int, Any]:
        return {
            pk: workspace.mark(p.short, p.tone, p.incidents)
            for pk, s in environment_state.states(request, records).items()
            if (p := s.problem)
        }

    @computed(schema=ALERT, detail_only=True)
    def alert(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The line under the name, only while something is wrong."""
        return {
            pk: (p := s.problem)
            and {
                "tone": p.tone,
                "icon": p.icon,
                "text": p.text,
                "href": p.href,
                "more": max(p.incidents - 1, 0),
                "tab": "incidents_tab" if p.incidents > 1 else "",
            }
            for pk, s in environment_state.states(request, records).items()
        }


class ProjectProblems(Extends):
    """The project card says how its environments are, those the person may see."""

    _inherit = "tenancy.Project"
    # each row sends the look of its own words; this one is the fixed one
    status_look = {"environment_health": {"All healthy": ("success", "check")}}

    @computed(schema={"type": "string"})
    def environment_health(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        return {pk: word for pk, (word, _) in _project_health(records, request).items()}

    @computed(schema=LOOK)
    def environment_health_look(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        return {pk: look for pk, (_, look) in _project_health(records, request).items()}

    # behind the filter; no column shows it
    @computed(
        schema={"type": "integer", "nullable": True},
        groups="view_inventory:assigned",
        search="with_open_incidents",
    )
    def open_incidents(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        rows = environment_state.readable_active(request)
        rows = rows.filter(environment__project__in=records)
        found = Counter(rows.values_list("environment__project_id", flat=True))
        return {record.pk: found[record.pk] or None for record in records}

    @classmethod
    def with_open_incidents(cls, request: Request) -> Q:
        found = environment_state.readable_active(request).filter(environment__isnull=False)
        return Q(pk__in=found.values("environment__project_id"))

    # behind the filter; no column shows it
    @computed(
        schema={"type": "integer", "nullable": True},
        groups="view_inventory:assigned",
        search="with_a_problem",
    )
    def environment_problems(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        states = _project_states(records, request)
        return {pk: sum(1 for s in own if s.problem) or None for pk, own in states.items()}

    @classmethod
    def with_a_problem(cls, request: Request) -> Q:
        # judged as the sign is, so over every project the person may list
        def read() -> Q:
            projects = list(visible_projects(authority_of(request)))
            states = _project_states(projects, request)
            return Q(pk__in=[pk for pk, own in states.items() if any(s.problem for s in own)])

        return once(request, ("projects_with_a_problem",), read)


def _project_health(records: Sequence[Any], request: Request) -> dict[int, Any]:
    states = _project_states(records, request)
    return {pk: environment_state.summary(own) for pk, own in states.items()}


def _project_states(
    records: Sequence[Any], request: Request
) -> dict[int, list[environment_state.State]]:
    """One judgement of all the environments of the page, so no query per card."""

    def read() -> dict[int, list[environment_state.State]]:
        rows = list(visible_environments(authority_of(request)).filter(project__in=records))
        states = environment_state.states(request, rows)
        found: dict[int, list[environment_state.State]] = {record.pk: [] for record in records}
        for env in rows:
            found[env.project_id].append(states[env.pk])
        return found

    return once(request, ("project_states", *sorted(r.pk for r in records)), read)


class HostMonitoring(Extends):
    _inherit = "agents.Host"

    @computed(schema=health.SCHEMA)
    def health(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        """The agent connection, the server's values and its clock skew."""
        return health.for_hosts(records)


def _panel(subject: str, allowed: bool, sources: list[Any]) -> dict[str, Any]:
    return {"allowed": allowed, "subject": subject, "sources": [s.shown() for s in sources]}


WHOLE_PROXY = "This is the log of {proxy}, for all sites of this server."
AGENT_TOO_OLD = (
    "Update the agent on this server: until then only administrators can read the web proxy's log."
)
REMOVED = (
    "A site, an Odoo service or a database was removed from this server and may still have"
    " visitors: until {day} only administrators can read the web proxy's log."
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
            out[record.pk] = _panel(subject, False, []) | {"links": []}
        else:
            links = _pages(request, found, sources)
            own = sources if links is None else [s for s in sources if s.kind != "file"]
            out[record.pk] = _panel(subject, True, own) | {"links": _by_page(links or {})}
            if log_sources.agent_too_old(found.host_id):
                out[record.pk]["notice"] = AGENT_TOO_OLD
            elif not any(s.key.startswith("proxy") for s in sources) and (
                opens := relay.proxy_opens_at(request.user, found)
            ):
                day = f"{opens.day} {opens:%B %Y}"
                out[record.pk]["notice"] = REMOVED.format(day=day)
    return out


def _pages(
    request: Request, subject: Any, sources: Sequence[Any]
) -> dict[str, dict[str, str]] | None:
    """Where the logs of the whole server (PostgreSQL, web proxy) are read instead, by source key:
    on the pages of their resources; of several sites one that leads to the environment. None for
    a person who opens no such page: the logs they may read stay in the list."""
    from discovery.models import Relation
    from discovery.visibility import visible_resources
    from discovery.workspace import KIND_GROUPS, resource_route
    from monitoring.logs import relay
    from monitoring.logs import sources as log_sources

    page = authority_of(request, VIEW_INVENTORY, fresh_in_writes=True)
    found: dict[str, dict[str, str]] = {}
    if not page.holds(DISCOVER_HOSTS, "all"):  # who opens the page of something on a server
        return None
    own_sites = Relation.objects.filter(
        kind="routes_to",
        source=OuterRef("pk"),
        target__relations_out__kind="serves",
        target__relations_out__target__environment_id=subject.pk,
    )
    whole_server = visible_resources(page).filter(
        host_id=subject.host_id, state="adopted", kind__in=("postgres_server", "route")
    )
    may_read = relay.may_read_all(request.user, subject.host_id)
    seen = set()
    for resource in whole_server.order_by(Exists(own_sites).desc(), "pk"):
        if resource.kind == "route" and resource.flavor in seen:  # one log for all its sites
            continue
        seen.add(resource.flavor)
        route = resource_route(resource, servers=True, project=None)
        link = {"label": KIND_GROUPS[resource.kind], "to": f"{route}#tab=logs_tab"}
        for source in log_sources.for_resource(resource, may_read):
            found.setdefault(source.key, {**link, "source": source.key})
    return {s.key: found[s.key] for s in sources if s.key in found}


def _by_page(links: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    """One link for each page: two logs of one web proxy stand on the same."""
    return list({link["to"]: link for link in reversed(links.values())}.values())[::-1]


def _host_panels(records: Sequence[Any], request: Request) -> dict[Any, Any]:
    """The log of the server's agent. Servers belong to no client: one administrator check answers
    for the whole page."""
    from monitoring.logs import relay
    from monitoring.logs import sources as log_sources

    pks = [r.pk for r in records]
    allowed = relay.can_view_hosts(request.user, pks)
    return {
        pk: _panel(
            f"host:{pk}", allowed, log_sources.for_subject(pk, None, bool) if allowed else []
        )
        for pk in pks
    }


def _resource_panels(records: Sequence[Any], request: Request) -> dict[Any, Any]:
    from monitoring.logs import relay

    out: dict[Any, Any] = {}
    for record in records:
        subject = f"resource:{record.pk}"
        try:
            sources = relay.sources_of(
                request.user, relay.authorize(request.user, "resource", record.pk)
            )
        except Http404:
            sources = []
        out[record.pk] = _panel(subject, bool(sources), sources)
        if sources and record.kind == "route":  # its name is one site's
            servers = authority_of(request).holds(DISCOVER_HOSTS, "all")
            on = f" on {record.host.name}" if servers else ""
            out[record.pk]["notice"] = WHOLE_PROXY.format(proxy=f"{record.flavor}{on}")
    return out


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


class HostLogs(Extends):
    _inherit = "agents.Host"

    @computed(schema={"type": "boolean"})
    def can_view_logs(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        return {pk: p["allowed"] for pk, p in _host_panels(records, request).items()}

    @computed(schema=LOGS_SCHEMA)
    def logs(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        return _host_panels(records, request)


class ResourceLogs(Extends):
    _inherit = "discovery.Resource"

    @computed(schema={"type": "boolean"}, detail_only=True)
    def can_view_logs(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """The Logs tab is there for a kind with a log, for whoever the relay would let read it."""
        return {pk: p["allowed"] for pk, p in _resource_panels(records, request).items()}

    @computed(schema=LOGS_SCHEMA, detail_only=True)
    def logs(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        return _resource_panels(records, request)


class IncidentThread(MailThread):
    _inherit = "monitoring.Incident"
    tracked_fields = ("state", "severity", "acknowledged_by", "acknowledged_note")

    def track_subtype(self, changed: set[str]) -> str:
        if "state" in changed:
            return "monitoring.incident.state"
        return super().track_subtype(changed)
