"""What fleet brings to the shell (`base/shell_parts.py`): servers and operations."""

from collections.abc import Iterable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from django.db.models import Q, QuerySet
from rest_framework.request import Request
from rest_framework.serializers import ListSerializer

from base.accounts.authority import visible_environments
from base.accounts.models import ADMINISTRATOR
from base.accounts.read_api import display_name
from base.accounts.scoping import authority_of
from base.shell_parts import (
    SOON,
    URGENT,
    AttentionKind,
    AttentionSource,
    Pin,
    SearchKind,
    attention_item,
    no_clients,
)
from base.view_engine.looks import look
from fleet.agents import services as agent_services
from fleet.agents import tools
from fleet.agents.api import HostViewSet, latest_agent
from fleet.controllers import agent_views
from fleet.operations import approvals, decisions, record_filters
from fleet.operations.api import OperationSerializer, OperationViewSet
from fleet.operations.models import Operation, OperationTarget

_OPERATION_KINDS = {
    "failed": "failed_operation",
    "needs_attention": "operation_needs_attention",
    "rejected": "rejected_operation",
}


def _named_clients(request: Request, operations: list[Any]) -> set[tuple[Any, int]]:
    """(operation, client) of the environment that an operation on a server is for, for who sees
    that environment."""
    steps = record_filters.first_steps(operations)
    of = record_filters.environments_of(operations, steps)
    seen = visible_environments(authority_of(request)).filter(pk__in=of.values())
    clients = dict(seen.values_list("pk", "client_id"))
    return {(operation, clients[pk]) for operation, pk in of.items() if pk in clients}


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


def _waiting_operations(request: Request, view: Any) -> QuerySet[Operation]:
    found: QuerySet[Operation] = view.get_queryset().filter(
        Q(state__in=["waiting_for_approval", "failed", "needs_attention"])
        | Q(state="rejected", principal=request.user)  # the requester must act
    )
    return found.exclude(Operation.ended())


def _operation_clients(request: Request, view: Any) -> Iterable[int | None]:
    operations = list(_waiting_operations(request, view))
    targets = OperationTarget.objects.filter(operation__in=operations)
    pairs = set(targets.values_list("operation_id", "client_id"))
    return [client for _, client in pairs | _named_clients(request, operations)]


def _operation_items(request: Request, view: Any) -> list[dict[str, Any]]:
    operations = list(_waiting_operations(request, view))
    clients, production = _operation_targets(operations)
    for operation, client in _named_clients(request, operations):
        clients.setdefault(operation, set()).add(client)
    titles = operation_names(request, operations)
    reasons = decisions.rejection_reasons(operations)
    approver = approvals.approval_context(request.user, request)  # type: ignore[arg-type]
    items = []
    for obj, title in zip(operations, titles, strict=True):
        reason = reasons.get(str(obj.pk))
        item = attention_item(
            _OPERATION_KINDS.get(obj.state, obj.state),
            obj,
            title,
            obj.updated_at,
            f"/operations/{obj.pk}",
            clients.get(obj.pk, set()),
            obj.pk in production,
            detail=f"Reason: {reason}" if reason else "",
        )
        waits = obj.state == Operation.State.WAITING_FOR_APPROVAL
        if waits or obj.state == Operation.State.FAILED:  # who asked tells two rows apart
            item["requested_by"] = display_name(obj.principal)
            item["requested_at"] = obj.created_at
        items.append({**item, "mine": waits and approvals.may_approve(approver, obj)})
    return items


def operation_names(request: Request, operations: list[Any]) -> list[str]:
    """The names as the list gives them, with only what the caller may see."""
    many = OperationSerializer(operations, many=True, context={"request": request})
    # the rows' own serializer, whose cached lookups then cover all of them
    one = cast(ListSerializer[Any], many).child
    assert isinstance(one, OperationSerializer)
    return [one.get_title(operation) for operation in operations]


def _host_items(request: Request, view: Any) -> list[dict[str, Any]]:
    items = []
    for host in view.get_queryset():
        state = agent_services.host_status(host)
        if state == "enrolled":
            continue
        agent = latest_agent(host)
        raised = agent.last_seen if agent and agent.last_seen else host.created_at
        kind = "pending_host" if state == "pending" else "offline_host"
        item = attention_item(kind, host, host.name, raised, f"/hosts/{host.pk}", set())
        shown = look("agents.Host", "card_status", state)
        items.append(
            {**item, "status": shown["label"], "tone": shown["tone"], "icon": shown["icon"]}
        )
    return items


def _tool_items(request: Request, view: Any) -> list[dict[str, Any]]:
    """SHISO's own health: it could not get a program that servers need."""
    return [
        attention_item(
            "tool_missing",
            SimpleNamespace(pk=program),
            program,
            datetime.fromtimestamp(tools.failed_at(), UTC),
            "/servers",
            set(),
            detail=tools.problem(program),
        )
        for program in tools.PROGRAMS
        if tools.failure(program)
    ]


ATTENTION = [
    AttentionSource(
        _tool_items,
        (AttentionKind("tool_missing", "Not downloaded", URGENT, "danger", "cross"),),
        permission=ADMINISTRATOR,
        clients=no_clients,
    ),
    AttentionSource(
        _operation_items,
        (
            AttentionKind("waiting_for_approval", "Waiting for approval", SOON, "warning", "clock"),
            AttentionKind("failed_operation", "Failed", URGENT, "danger", "cross"),
            AttentionKind(
                "operation_needs_attention", "Needs attention", URGENT, "warning", "warning"
            ),
            AttentionKind("rejected_operation", "Rejected", URGENT, "danger", "cross"),
        ),
        viewset=OperationViewSet,
        clients=_operation_clients,
    ),
    AttentionSource(
        _host_items,
        (
            AttentionKind("offline_host", "Offline", URGENT, "danger", "cross"),
            AttentionKind("pending_host", "Waiting to enrol", SOON, "neutral", "clock"),
        ),
        viewset=HostViewSet,
        clients=no_clients,
    ),
]

SEARCH = [
    SearchKind("host", "hosts", HostViewSet, sequence=40),
    SearchKind(
        "operation",
        "operations",
        OperationViewSet,
        sequence=60,
        labels=operation_names,
        context=lambda operation: str(operation.status),
        text_id=True,
    ),
]

PINS = [Pin("host", "hosts", HostViewSet)]

# The contract's error body, when SHISO itself fails on `/agent/v1/`.
SERVER_ERROR = agent_views.server_error
