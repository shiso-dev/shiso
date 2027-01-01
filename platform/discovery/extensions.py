"""What discovery adds to the models of the modules it depends on (decision 0163)."""

import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from django.db import models
from django.db.models import Count, Min, Q, QuerySet
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts import action_reasons, permission_keys
from base.accounts.action_reasons import NotAllowed
from base.accounts.authority import AuthorityContext
from base.accounts.scoping import authority_of
from base.inheritance import Extends, compute, computed, once
from base.tenancy.models import Environment
from base.view_engine.model_api import ModelAction
from discovery import adoption, capabilities, visibility, workspace
from discovery import observation as observed
from discovery.host_clients import with_client_summary
from discovery.models import DriftProposal, Resource, Scan
from discovery.models.relation import HAS_SERVED
from discovery.read_serializers import ObservationSerializer
from fleet.agents.models import Host
from fleet.operations import service_buttons
from fleet.operations.models import Operation
from fleet.permission_keys import DISCOVER_HOSTS
from fleet.service_control import planning
from mail.extensions import with_chatter
from mail.models import Message, TrackingValue
from mail.thread import MailThread

SUMMARY = {
    "type": "object",
    "required": ["runtime", "databases", "observation", "latest_operation"],
    "properties": {
        "runtime": {
            "type": "object",
            "nullable": True,
            "properties": {
                "version": {"type": "string"},
                "edition": {"type": "string"},
                "id": {"type": "integer"},
                "name": {"type": "string"},
                "host": {"type": "integer"},
                "host_name": {"type": "string"},
            },
            "required": ["version", "edition"],
        },
        "databases": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "host": {"type": "integer"},
                },
                "required": ["id", "name"],
            },
        },
        "observation": {"$ref": "#/components/schemas/Observation"},
        "latest_operation": {
            "allOf": [{"$ref": "#/components/schemas/Operation"}],
            "nullable": True,
        },
    },
}
MARK = {
    "type": "object",
    "nullable": True,
    "required": ["label", "rank", "tone"],
    "properties": {
        "label": {"type": "string"},
        "rank": {"type": "integer"},
        "tone": {"type": "string"},
    },
}
SHARING = {"type": "string", "nullable": True}
SHARING_RESOURCES = {
    "type": "array",
    "nullable": True,
    "items": {
        "type": "object",
        "properties": {
            "type": {"type": "string"},
            "id": {"type": "integer"},
            "name": {"type": "string"},
            "host": {"type": "integer"},
        },
        "required": ["type", "id", "name"],  # `host`: for whoever may open servers
    },
}


def observation_data(
    resources: list[Any], sampled: Mapping[int, datetime] | None = None
) -> dict[str, Any]:
    return dict(ObservationSerializer(observed.observation(resources, sampled=sampled)).data)


def _resources(request: Request, records: Sequence[Environment]) -> dict[int, list[Any]]:
    ids = [env.pk for env in records]
    key = ("environment_resources", *ids)
    return once(request, key, lambda: observed.environment_resources(ids))


class ProjectDiscovery(Extends):
    """The project card counts its environments by how fresh their last check is."""

    _inherit = "tenancy.Project"
    status_look = {"environment_statuses": Resource.status_look["observation"]}


class EnvironmentDiscovery(Extends):
    _inherit = "tenancy.Environment"
    status_look = {
        "observation": Resource.status_look["observation"],
        "runtime_sharing": workspace.ISOLATION_LOOK,
        "server_sharing": workspace.ISOLATION_LOOK,
    }

    @computed(schema={"$ref": "#/components/schemas/Observation"}, search="with_observation")
    def observation(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """When each environment was last checked, from the resources adopted into it."""
        resources = _resources(request, records)
        sampled = observed.sampled_for([r for rows in resources.values() for r in rows])
        return {env.pk: observation_data(resources[env.pk], sampled) for env in records}

    @classmethod
    def with_observation(cls, request: Request) -> Q:
        """The environments that something was seen of; the others are "Not checked yet"."""
        found = observed.observed_environments(request)
        return Q(pk__in=[env.pk for env, o in found if o["freshness"] != "unknown"])

    @classmethod
    def problems(cls, records: Sequence[Environment], request: Request) -> dict[int, Any]:
        """The mark of each environment that has a problem (`workspace.mark`). `discovery` knows
        an old check only; `monitoring` answers in its place."""
        seen = compute(records, request, "observation")["observation"]
        return {
            pk: workspace.mark(words, "warning")
            for pk, one in seen.items()
            if (words := workspace.last_check(one["freshness"]))
        }

    @computed(schema=MARK)
    def problem(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The mark in the side list and the order of the project's table."""
        found = cls.problems(records, request)
        return {env.pk: found.get(env.pk) for env in records}

    @computed(schema={"type": "string"})
    def odoo_version(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The versions of the environment's Odoo services, of those the person may see."""
        resources = _resources(request, records)
        services = [r for rows in resources.values() for r in rows if r.kind == "runtime"]
        permitted = set(
            visibility.visible_resources(cls._inventory(request))
            .filter(pk__in=[r.pk for r in services])
            .values_list("pk", flat=True)
        )
        return {
            pk: ", ".join(
                sorted(
                    {
                        capabilities.effective_value(r, "version")
                        for r in rows
                        if r.kind == "runtime" and r.pk in permitted
                    }
                    - {"unknown"}
                )
            )
            for pk, rows in resources.items()
        }

    @computed(schema=SUMMARY, detail_only=True)
    def summary(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The runtime, databases, observation and newest operation the environment page shows."""
        ctx = authority_of(request)
        resources = _resources(request, records)
        sampled = observed.sampled_for([r for rows in resources.values() for r in rows])
        permitted = set(
            visibility.visible_resources(cls._inventory(request))
            .filter(pk__in=[r.pk for rs in resources.values() for r in rs])
            .values_list("pk", flat=True)
        )
        return {
            env.pk: cls._summary(env, resources[env.pk], permitted, ctx, request, sampled)
            for env in records
        }

    @computed(schema=SHARING, detail_only=True)
    def runtime_sharing(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """How the environment's Odoo service is shared, as the caller may see it."""
        return cls._sharing(records, request, "runtime_sharing")

    @computed(schema=SHARING, detail_only=True)
    def server_sharing(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """How the environment's PostgreSQL server is shared, as the caller may see it."""
        return cls._sharing(records, request, "server_sharing")

    @computed(schema=SHARING_RESOURCES, detail_only=True)
    def sharing_resources(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """Link targets to the resources the sharing words name."""
        return cls._sharing(records, request, "sharing_resources")

    @classmethod
    def statuses(cls, records: Sequence[Environment], request: Request) -> dict[int, str]:
        """The freshness of the last check, on the card of the project."""
        observations = compute(records, request, "observation")["observation"]
        known: dict[int, str] = super().statuses(records, request)  # type: ignore[misc]
        return known | {pk: seen["freshness"] for pk, seen in observations.items()}

    @staticmethod
    def _inventory(request: Request) -> AuthorityContext:
        return authority_of(request, permission_keys.VIEW_INVENTORY, fresh_in_writes=True)

    @classmethod
    def _sharing(cls, records: Sequence[Environment], request: Request, key: str) -> dict[Any, Any]:
        resources = _resources(request, records)
        visible = visibility.visible_resources(cls._inventory(request))
        servers = authority_of(request).holds(DISCOVER_HOSTS, "all")
        return {
            env.pk: workspace.environment_sharing(resources[env.pk], visible, servers)[key]
            for env in records
        }

    @staticmethod
    def _summary(
        env: Environment,
        resources: list[Any],
        permitted: set[int],
        ctx: AuthorityContext,
        request: Request,
        sampled: Mapping[int, datetime],
    ) -> dict[str, Any]:
        runtimes = sorted(
            (r for r in resources if r.kind == "runtime" and r.pk in permitted),
            key=lambda r: r.pk,
        )
        runtime: dict[str, Any] | None = None
        if runtimes:
            resource = runtimes[0]
            runtime = {
                "version": capabilities.effective_value(resource, "version"),
                "edition": capabilities.effective_value(resource, "edition"),
            }
            runtime.update(id=resource.pk, name=resource.name)
            if ctx.holds(DISCOVER_HOSTS, "all"):
                runtime.update(host=resource.host_id, host_name=resource.host.name)
        databases = [
            {
                "id": r.pk,
                "name": r.name,
                **({"host": r.host_id} if ctx.holds(DISCOVER_HOSTS, "all") else {}),
            }
            for r in sorted(resources, key=lambda r: r.pk)  # a stable order, not the query's
            if r.kind == "database" and r.pk in permitted
        ]
        from fleet.operations.latest import latest_operation_for  # api of fleet, not at start

        return {
            "runtime": runtime,
            "databases": databases,
            "observation": observation_data(resources, sampled),
            "latest_operation": latest_operation_for(env, ctx, {"request": request}),
        }


class OperationDiscovery(Extends):
    _inherit = "operations.Operation"

    def audit_targets(self) -> list[tuple[str, list[str]]]:
        scans = Scan.objects.filter(operation_id=self.pk).values_list("pk", flat=True)
        return [*super().audit_targets(), ("discovery.scan", [str(pk) for pk in scans])]  # type: ignore[misc]

    @classmethod
    def retention_holds(cls) -> QuerySet[Operation]:
        """Also the operations whose scan the inventory still references."""
        from discovery.retention import referenced_scans

        held = Operation.objects.filter(pk__in=referenced_scans().values("operation_id"))
        return super().retention_holds() | held  # type: ignore[misc,no-any-return]

    @classmethod
    def with_own_period(cls) -> QuerySet[Operation]:
        from discovery.retention import rescans

        return super().with_own_period() | rescans()  # type: ignore[misc,no-any-return]

    @classmethod
    def delete_children(cls, ids: Sequence[uuid.UUID]) -> Counter[str]:
        """Also their scans; a settled proposal lets go of its scan first and keeps its summary."""
        from base.retention import delete_protected

        counts: Counter[str] = super().delete_children(ids)  # type: ignore[misc]
        DriftProposal.objects.filter(scan__operation_id__in=ids).exclude(
            state=DriftProposal.State.OPEN
        ).update(scan=None)
        counts["scans"] = delete_protected(Scan.objects.filter(operation_id__in=ids))
        return counts


class HostDiscovery(Extends):
    _inherit = "agents.Host"

    @classmethod
    def shape(cls, hosts: QuerySet[Host], ctx: AuthorityContext) -> QuerySet[Host]:
        return with_client_summary(super().shape(hosts, ctx), ctx)  # type: ignore[misc]

    @computed(
        store=True,
        groups="everywhere",
        depends=["resources.environment.client"],
        field=models.IntegerField(null=True),
    )
    def compute_sole_client(cls, records: Sequence[Host], request: None) -> dict[Any, Any]:
        """The one client every adopted resource on the server belongs to; none if no resource
        is adopted or if several clients are behind it."""
        counts = cls._client_counts(records)
        return {host.pk: client if count == 1 else None for host, (client, count) in counts}

    @computed(
        store=True,
        groups="everywhere",
        depends=["resources.environment.client"],
        field=models.PositiveIntegerField(default=0),
    )
    def compute_client_count(cls, records: Sequence[Host], request: None) -> dict[Any, Any]:
        """How many clients have an adopted resource on the server."""
        return {host.pk: count for host, (_, count) in cls._client_counts(records)}

    @staticmethod
    def _client_counts(records: Sequence[Host]) -> list[tuple[Host, tuple[int | None, int]]]:
        rows = (
            Resource.objects.filter(host__in=records, environment__isnull=False)
            .order_by()
            .values("host")
            .annotate(
                first=Min("environment__client"), n=Count("environment__client", distinct=True)
            )
        )
        found = {row["host"]: (row["first"], row["n"]) for row in rows}
        return [(host, found.get(host.pk, (None, 0))) for host in records]

    @computed(schema={"type": "boolean"})
    def scanned(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        """Whether a scan has finished on the server; an unscanned one's workspace offers a scan."""
        done = set(
            Scan.objects.filter(host__in=records, state=Scan.State.SUCCEEDED).values_list(
                "host_id", flat=True
            )
        )
        return {host.pk: host.pk in done for host in records}


class ResourceServiceControl(Extends):
    """Restart, start and stop of one Odoo service, for who may control it on its server."""

    _inherit = "discovery.Resource"

    record_actions = tuple(service_buttons.service_button(verb) for verb in service_buttons.VERBS)


NOTHING_TO_REPAIR = NotAllowed("Nothing to repair here.")


def _open_change(resource: Any) -> Any:
    return resource.proposals.filter(state=DriftProposal.State.OPEN).order_by("pk").last()


CHANGED_MEANWHILE = "This changed meanwhile. Read it again."


def check_accept_change(ctx: AuthorityContext, resource: Any) -> str | None:
    if resource.kind != "runtime":
        return NOTHING_TO_REPAIR
    # a window opened before the change was closed is told so, not refused as by role
    proposal = _open_change(resource) or resource.proposals.order_by("pk").last()
    if proposal is None:
        return NOTHING_TO_REPAIR
    proposal.resource = resource
    if "present" in proposal.changes and not resource.status.get("missing"):
        return CHANGED_MEANWHILE  # a later scan found it again
    reason = adoption.check_accept_proposal(adoption.adopt_context(ctx.user()), proposal)
    return CHANGED_MEANWHILE if reason == action_reasons.PROPOSAL_STATE else reason


class ShownChange(serializers.Serializer[Any]):
    change = serializers.IntegerField()  # the `open_change_id` of the page that asked


def _accept_change(request: Request, resource: Any, data: dict[str, Any]) -> dict[str, Any]:
    from discovery.guided_api import run_service  # an API module; not at model start

    def accept() -> None:
        proposal = _open_change(resource)
        if proposal is None or proposal.pk != data["change"]:
            raise adoption.Conflict(CHANGED_MEANWHILE)
        adoption.resolve_proposal(request.user, proposal.pk, True)

    run_service(accept)
    return {}


def _offered_change(resource: Any, request: Request) -> Any:
    """The open change the page says to who may accept it, also a stale one, else None."""

    def build() -> Any:
        reason = check_accept_change(authority_of(request), resource)
        # a stale one keeps its button, grey, with why
        said = reason in (None, action_reasons.PROPOSAL_STALE)
        return _open_change(resource) if said else None

    return once(request, ("open_change", resource.pk), build)


def check_assign_again(ctx: AuthorityContext, resource: Any) -> str | None:
    """A database whose service is "replaced". Only an administrator's word repairs that."""
    if resource.kind != "database" or resource.environment_id is None or not ctx.is_administrator:
        return NOTHING_TO_REPAIR
    if not _replaced_serving(resource):
        return NOTHING_TO_REPAIR
    return adoption.check_edit(adoption.adopt_context(ctx.user()), resource)


def _assign_again(request: Request, resource: Any, data: dict[str, Any]) -> dict[str, Any]:
    from discovery.guided_api import run_service  # an API module; not at model start

    same = {"environment": resource.environment_id}
    run_service(lambda: adoption.change_resource(request.user, resource.pk, "edit", same))
    return {}


def _replaced_serving(database: Any) -> list[Any]:
    """The Odoo services of this database that are "replaced"."""
    serving = Resource.objects.filter(
        kind="runtime",
        state="adopted",
        relations_out__kind="serves",
        relations_out__target=database,
    ).distinct()
    return [service for service in serving if service.judged()[1] == "replaced"]


def _warning(text: str, link: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "tone": "warning",
        "icon": "triangle-alert",
        "text": text,
        "href": None,
        "more": 0,
        "tab": "",
        "link": link,
    }


def _unsure_database(database: Any) -> dict[str, Any]:
    """Why a database has "Assign again": what SHISO doubts, named."""
    services = " and ".join(service.name for service in _replaced_serving(database))
    environment = database.environment
    return _warning(
        f"SHISO is not certain that {services} belongs to "
        f"{environment.project.name} / {environment.name}."
    )


DOUBT_LINE = {
    "type": "object",
    "nullable": True,
    "required": ["tone", "icon", "text", "href", "more", "tab", "link"],
    "properties": {
        "tone": {"type": "string"},
        "icon": {"type": "string"},
        "text": {"type": "string"},
        "href": {"type": "string", "nullable": True},
        "more": {"type": "integer"},
        "tab": {"type": "string"},
        "link": {
            "type": "object",
            "nullable": True,
            "properties": {"label": {"type": "string"}, "href": {"type": "string"}},
            "required": ["label", "href"],
        },
    },
}


class ResourceRepair(Extends):
    """The ways out for an Odoo service that changed its place: accept the change on the service,
    or assign its database again."""

    _inherit = "discovery.Resource"

    record_actions = (
        ModelAction(
            key="accept_change",
            check=check_accept_change,
            run=_accept_change,
            arguments=ShownChange,
            shows_reason=True,
        ),
        ModelAction(
            key="assign_again", check=check_assign_again, run=_assign_again, shows_reason=True
        ),
    )

    @computed(schema={"type": "string"}, detail_only=True)
    def open_change(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """What changed, old and new, for whoever may accept it; else empty."""
        found = {}
        for resource in records:
            proposal = _offered_change(resource, request)
            changes = proposal.changes if proposal else {}
            found[resource.pk] = ", ".join(
                f"{key.replace('_', ' ').capitalize()}: {change['from']} \u2192 {change['to']}"
                for key, change in changes.items()
            )
        return found

    @computed(schema={"type": "integer", "nullable": True}, detail_only=True)
    def open_change_id(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Which change `open_change` says, sent back by who accepts it."""
        return {r.pk: getattr(_offered_change(r, request), "pk", None) for r in records}

    @computed(schema={"type": "boolean"}, detail_only=True)
    def open_change_gone(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether that change is that the service is no longer found."""
        found = {r.pk: _offered_change(r, request) for r in records}
        return {pk: bool(p and "present" in p.changes) for pk, p in found.items()}

    @computed(schema=DOUBT_LINE, detail_only=True)
    def service_doubt(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Why this service cannot be controlled from its environment, with the database to assign
        again where that is the way out."""
        ctx = authority_of(request, permission_keys.VIEW_INVENTORY, fresh_in_writes=True)
        return {resource.pk: cls._doubt(ctx, resource) for resource in records}

    @staticmethod
    def _doubt(ctx: AuthorityContext, resource: Any) -> dict[str, Any] | None:
        if check_assign_again(ctx, resource) is None:
            return _unsure_database(resource)
        if resource.kind != "runtime" or resource.state != "adopted":
            return None
        doubt = resource.judged()[1]
        if doubt not in planning.DOUBTS:
            return None
        database = None
        if doubt == "replaced":
            served = resource.relations_out.filter(kind="serves").values("target")
            database = (
                visibility.visible_resources(ctx).filter(pk__in=served).order_by("pk").first()
            )
        link = None
        if database is not None:
            link = {"label": database.name, "href": f"/resources/{database.pk}"}
        return _warning(planning.DOUBTS[doubt], link)


class ResourceThread(MailThread):
    """People write about a service or a database. A scan saves every resource again and again: only
    what a person decides or has to know is tracked."""

    _inherit = "discovery.Resource"
    tracked_fields = ("state", "environment")

    def track_subtype(self, changed: set[str]) -> str:
        return "discovery.resource.state" if "state" in changed else super().track_subtype(changed)

    def chatter_open_to(self, ctx: AuthorityContext) -> bool:
        """Several clients can meet in one service, and a database can go from one to another. Its
        notes are for whoever reaches every environment it certainly serves and ever served, and
        for administrators when that is not known or it belongs to the whole server."""
        if ctx.everywhere:
            return True
        whose = self.__dict__.get("_whose_notes")
        if whose is None:  # the same for everybody who is asked about
            whose = self.__dict__["_whose_notes"] = self._whose_notes_are()
        return bool(whose) and whose <= ctx.environment_ids

    def _whose_notes_are(self) -> set[int | None]:
        resource = Resource.objects.filter(pk=self.pk).first()  # `self` may be only its key
        if resource is None or resource.kind not in ("runtime", "database"):
            return {None}
        if resource.kind == "database":
            now = {resource.environment_id}
        else:
            links = resource.relations_out.filter(kind__in=HAS_SERVED)  # earlier scans' too
            now = resource.certain_environments()
            now |= set(links.values_list("target__environment_id", flat=True))
        # Its own history only: clearing another record's must not open this one.
        moves = TrackingValue.objects.filter(
            field="environment",
            message__model="discovery.resource",
            message__record_id=str(resource.pk),
        ).values_list("old", "new")
        return now | {pk for move in moves for pk in move if pk is not None}

    def database_moved(self, old: int, new: int | None, actor: Any) -> None:
        """A database of this service was another environment's until now. The service keeps that
        in its own history: its notes from then stay closed to the next client."""
        message = self._write("Changed: environment", None)
        Message.objects.filter(pk=message.pk).update(author=actor)
        self._value(message, self._meta.get_field("environment"), old, new).save()

    @computed(schema={"type": "boolean"}, detail_only=True)
    def has_chatter(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether this person may open the resource's chatter; its form leaves it out if not."""
        return with_chatter(records, request)
