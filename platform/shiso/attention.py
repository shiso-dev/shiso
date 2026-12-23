"""One attention computation for the overview and scoped client counts."""

from typing import Any, cast

from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import Cursor
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.list_permissions import list_view
from base.accounts.lists import ListPagination
from base.tenancy.api import EnvironmentViewSet
from discovery import adoption, workspace
from discovery.api import ProposalViewSet, ResourceViewSet
from discovery.attention import separations
from discovery.models import Resource
from discovery.observation import environment_resources, observation, sampled_for
from fleet.agents import services as agent_services
from fleet.agents.api import HostViewSet
from fleet.agents.models import Host
from fleet.operations import decisions
from fleet.operations.api import OperationSerializer, OperationViewSet
from fleet.operations.models import OperationTarget
from fleet.permission_keys import DISCOVER_HOSTS
from monitoring.incident_api import IncidentViewSet

KINDS = (
    "waiting_for_approval",
    "failed_operation",
    "operation_needs_attention",
    "rejected_operation",
    "offline_host",
    "stale_environment",
    "unknown_environment",
    "open_proposal",
    "unassigned_database",
    "needs_separation",
    "same_project_not_approved",
    "open_incident",
)


# The wording of each kind in the Status column; the search box matches it too.
STATUS = {
    "waiting_for_approval": "Waiting for approval",
    "failed_operation": "Failed",
    "operation_needs_attention": "Needs attention",
    "rejected_operation": "Rejected",
    "offline_host": "Offline",
    "stale_environment": "Out of date",
    "unknown_environment": "Not checked yet",
    "open_proposal": "Suggested change",
    "unassigned_database": "Not adopted",
    "needs_separation": "Needs separation",
    "same_project_not_approved": "Same project and host, not approved",
    "open_incident": "Open incident",
}

# The look of each kind's word, as (tone, icon).
LOOKS = {
    "waiting_for_approval": ("warning", "clock"),
    "failed_operation": ("danger", "cross"),
    "operation_needs_attention": ("warning", "warning"),
    "rejected_operation": ("danger", "cross"),
    "offline_host": ("danger", "cross"),
    "stale_environment": ("warning", "clock"),
    "unknown_environment": ("neutral", "unknown"),
    "open_proposal": ("info", "bell"),
    "unassigned_database": ("neutral", "clock"),
    "needs_separation": ("danger", "cross"),
    "same_project_not_approved": ("warning", "warning"),
    "open_incident": ("danger", "warning"),
}

_URGENT = {
    "failed_operation",
    "rejected_operation",
    "offline_host",
    "operation_needs_attention",
    "needs_separation",
    "open_incident",
}
_SOON = {
    "waiting_for_approval",
    "stale_environment",
    "unknown_environment",
    "same_project_not_approved",
}
_OPERATION_KINDS = {
    "failed": "failed_operation",
    "needs_attention": "operation_needs_attention",
    "rejected": "rejected_operation",
}


def _priority(kind: str, production: bool) -> int:
    """Incidents and failures first, then what can wait; production first within each."""
    rank = 0 if kind in _URGENT else 1 if kind in _SOON else 2
    return rank * 2 + (not production)


def _item(
    kind: str,
    obj: Any,
    label: str,
    raised: Any,
    route: str,
    clients: set[int],
    production: bool = False,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "id": str(obj.pk),
        "label": label,
        "raised_at": raised,
        "route": route,
        "clients": clients,
        "key": f"{raised.isoformat()}|{kind}|{obj.pk}",
        "priority": _priority(kind, production),
    }


def _operation_targets(operations: list[Any]) -> tuple[dict[Any, set[int]], set[Any]]:
    """The clients of each operation, and the operations that target production."""
    clients: dict[Any, set[int]] = {}
    production: set[Any] = set()
    for pk, client, kind in OperationTarget.objects.filter(operation__in=operations).values_list(
        "operation_id", "client_id", "target_environment__kind"
    ):
        if kind == "production":
            production.add(pk)
        if client is not None:
            clients.setdefault(pk, set()).add(client)
    return clients, production


def _operation_items(request: Request, view: Any) -> list[dict[str, Any]]:
    operations = list(
        view.get_queryset().filter(
            Q(state__in=["waiting_for_approval", "failed", "needs_attention"])
            | Q(state="rejected", principal=request.user)  # the requester must act
        )
    )
    clients, production = _operation_targets(operations)
    serializer = OperationSerializer(operations, many=True, context={"request": request})
    reasons = decisions.rejection_reasons(operations)
    items = []
    for obj, data in zip(operations, serializer.data, strict=True):
        label = data["summary"]
        if str(obj.pk) in reasons:
            label = f"{label} Reason: {reasons[str(obj.pk)]}"
        items.append(
            _item(
                _OPERATION_KINDS.get(obj.state, obj.state),
                obj,
                label,
                obj.updated_at,
                f"/operations/{obj.pk}",
                clients.get(obj.pk, set()),
                obj.pk in production,
            )
        )
    return items


def _host_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    for host in view.get_queryset():
        agents = list(host.agents.all())
        agent = max(agents, key=lambda a: (a.revoked_at is None, a.created_at), default=None)
        if (
            host.state == "revoked"
            or agent is None
            or agent_services.agent_status(agent) != "online"
        ):
            raised = agent.last_seen if agent and agent.last_seen else host.created_at
            item = _item("offline_host", host, host.name, raised, f"/hosts/{host.pk}", set())
            state = agent_services.host_status(host)
            # listed for its agent even when another agent of it answers: then it reads offline
            tone, icon, word = Host.LOOK["offline" if state == "enrolled" else state]
            items.append({**item, "status": word, "look": (tone, icon)})
    return items


def _environment_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    environments = list(view.get_queryset())
    grouped = environment_resources([env.pk for env in environments])
    sampled = sampled_for([r for rows in grouped.values() for r in rows])
    for env in environments:
        obs = observation(grouped[env.pk], sampled=sampled)
        if obs["freshness"] in ("stale", "unknown"):
            route = f"/projects/{env.project_id}?view=workspace&child={env.pk}"
            items.append(
                _item(
                    f"{obs['freshness']}_environment",
                    env,
                    env.name,
                    obs["observed_at"] or env.client.created_at,
                    route,
                    {env.client_id},
                    env.kind == "production",
                )
            )
    return items


def _proposal_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    for proposal in view.get_queryset().filter(state="open"):
        resource = proposal.resource
        client_id = resource.environment.client_id if resource.environment_id else None
        route = resource_route(view.authority, resource)
        items.append(
            _item(
                "open_proposal",
                proposal,
                resource.name,
                proposal.created_at,
                route,
                {client_id} if client_id else set(),
            )
        )
    return items


def _resource_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    if adoption.may_adopt(view.adoption_authority):
        for resource in view.get_queryset().filter(
            kind="database", state="candidate", environment__isnull=True, adoption_visible=True
        ):
            label = f"{resource.name}, a database on a host"
            route = resource_route(view.authority, resource)
            items.append(
                _item("unassigned_database", resource, label, resource.first_seen, route, set())
            )
    shared = separations(view)
    names = workspace.environment_targets(
        {m["environment"] for _, members in shared for m in members}
    )
    for resource, members in shared:
        label = separation_label(resource, [names[m["environment"]]["name"] for m in members])
        route = resource_route(view.authority, resource)
        clients = {m["client"] for m in members}
        items.append(
            _item(
                resource.derived["isolation"], resource, label, resource.first_seen, route, clients
            )
        )
    return items


def _incident_items(request: Request, view: Any) -> list[dict[str, Any]]:
    """Open incidents only; the client counts come from `monitoring.extensions`."""
    return [
        _item(
            "open_incident",
            incident,
            incident.subject,
            incident.opened_at,
            f"/incidents/{incident.pk}",
            {incident.environment.client_id} if incident.environment else set(),
            incident.environment is not None and incident.environment.kind == "production",
        )
        for incident in view.get_queryset().filter(state="open").select_related("environment")
    ]


_SOURCES = (
    (OperationViewSet, _operation_items),
    (HostViewSet, _host_items),
    (EnvironmentViewSet, _environment_items),
    (ProposalViewSet, _proposal_items),
    (ResourceViewSet, _resource_items),
    (IncidentViewSet, _incident_items),
)


def attention_items(request: Request) -> list[dict[str, Any]]:
    # shortcut: materialise the visible collection; use a projection if measured poll cost grows.
    cached: list[dict[str, Any]] | None = getattr(request, "attention_items", None)
    if cached is not None:
        return cached
    items: list[dict[str, Any]] = []
    for viewset, source in _SOURCES:
        if view := list_view(request, viewset):
            items += source(request, view)
    request.attention_items = items  # type: ignore[attr-defined]
    return items


def separation_label(resource: Resource, visible: list[str]) -> str:
    """Names what is shared and, of the environments sharing it, only those the caller sees."""
    kind = workspace.KIND_LABELS[resource.kind]
    sharing = len(resource.derived.get("members", []))
    mine = ", ".join(visible)
    if len(visible) == sharing:
        who = f"used by {mine}"
    else:
        who = "shared with other environments" + (f", including {mine}" if mine else "")
    return f"{resource.name} ({kind}) is {who}."


def resource_route(ctx: Any, resource: Any) -> str:
    """The server workspace with the resource selected, else the address that finds it."""
    env = resource.environment if resource.environment_id else None
    route = workspace.resource_route(
        resource, servers=ctx.holds(DISCOVER_HOSTS, "all"), project=env and env.project_id
    )
    return route or f"/resources/{resource.pk}"


def _word(row: dict[str, Any]) -> str:
    """A server says its own state; every other kind has one word."""
    return str(row.get("status", STATUS[row["kind"]]))


class AttentionSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=KINDS)
    id = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    status = serializers.SerializerMethodField()
    tone = serializers.SerializerMethodField()
    icon = serializers.SerializerMethodField()
    raised_at = serializers.DateTimeField()
    route = serializers.CharField()

    def get_status(self, row: dict[str, Any]) -> str:
        return _word(row)

    def get_tone(self, row: dict[str, Any]) -> str:
        return str(row.get("look", LOOKS[row["kind"]])[0])

    def get_icon(self, row: dict[str, Any]) -> str:
        return str(row.get("look", LOOKS[row["kind"]])[1])


class AttentionPagination(ListPagination):
    """The same envelope/cursor validation, over the heterogeneous computed collection."""

    def paginate_queryset(self, queryset: Any, request: Request, view: Any = None) -> list[Any]:
        self.urgent = request.query_params.get("ordering") == "urgency"
        size = self.get_page_size(request)
        self.base_url = request.build_absolute_uri()
        self.cursor = self.decode_cursor(request)
        self.count = len(queryset)
        self.rows = sorted(queryset, key=self.position)
        self.page = self.rows
        if self.cursor:
            position = str(self.cursor.position or "")
            if position and (
                position.count("|") != (3 if self.urgent else 2) or not position[:4].isdigit()
            ):
                raise ValidationError({"cursor": "Invalid position."})
            reverse = self.cursor.reverse
            self.page = [
                row
                for row in self.rows
                if not position
                or (self.position(row) < position if reverse else self.position(row) > position)
            ]
            if self.cursor.offset:
                raise ValidationError({"cursor": "Invalid offset."})
            self.page = self.page[-size:] if reverse else self.page[:size]
        else:
            self.page = self.page[:size]
        return self.page

    def position(self, row: dict[str, Any]) -> str:
        return f"{row['priority']:04d}|{row['key']}" if self.urgent else str(row["key"])

    def _page_link(self, reverse: bool) -> str | None:
        if not self.page:
            return None
        boundary = self.position(self.page[0 if reverse else -1])
        if not any(
            self.position(row) < boundary if reverse else self.position(row) > boundary
            for row in self.rows
        ):
            return None
        return self.encode_cursor(Cursor(0, reverse, cast(Any, boundary)))


class AttentionView(APIView):
    @extend_schema(
        parameters=[
            OpenApiParameter("cursor", str),
            OpenApiParameter("page_size", {"type": "integer", "minimum": 1, "maximum": 100}),
            OpenApiParameter("client", int),
            OpenApiParameter("search", str),
            OpenApiParameter("ordering", str, enum=["urgency"]),
        ],
        responses=inline_serializer(
            "AttentionPage",
            fields={
                "count": serializers.IntegerField(min_value=0),
                "next": serializers.URLField(allow_null=True),
                "previous": serializers.URLField(allow_null=True),
                "results": AttentionSerializer(many=True),
            },
        ),
    )
    def get(self, request: Request) -> Response:
        if request.query_params.get("ordering", "urgency") != "urgency":
            raise ValidationError({"ordering": "Choose urgency ordering."})
        rows = attention_items(request)
        if "client" in request.query_params:
            try:
                client = int(request.query_params["client"])
            except ValueError:
                raise ValidationError({"client": "Must be an integer."}) from None
            rows = [row for row in rows if client in row["clients"]]
        if needle := request.query_params.get("search", "").strip().lower():
            rows = [
                row
                for row in rows
                if needle in row["label"].lower() or needle in _word(row).lower()
            ]
        paginator = AttentionPagination()
        page = paginator.paginate_queryset(rows, request, self)
        return paginator.get_paginated_response(AttentionSerializer(page, many=True).data)
