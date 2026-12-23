"""What fleet brings to the shell (`base/shell_parts.py`): servers and operations."""

from typing import Any

from django.db.models import Q
from rest_framework.request import Request

from base.shell_parts import (
    SOON,
    URGENT,
    AttentionKind,
    AttentionSource,
    Pin,
    SearchKind,
    attention_item,
)
from fleet.agents import services as agent_services
from fleet.agents.api import HostViewSet
from fleet.agents.models import Host
from fleet.controllers import agent_views
from fleet.operations import decisions
from fleet.operations.api import OperationSerializer, OperationViewSet
from fleet.operations.models import OperationTarget

_OPERATION_KINDS = {
    "failed": "failed_operation",
    "needs_attention": "operation_needs_attention",
    "rejected": "rejected_operation",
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
            attention_item(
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
            item = attention_item(
                "offline_host", host, host.name, raised, f"/hosts/{host.pk}", set()
            )
            state = agent_services.host_status(host)
            # listed for its agent even when another agent of it answers: then it reads offline
            tone, icon, word = Host.LOOK["offline" if state == "enrolled" else state]
            items.append({**item, "status": word, "tone": tone, "icon": icon})
    return items


ATTENTION = [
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
    ),
    AttentionSource(
        _host_items,
        (AttentionKind("offline_host", "Offline", URGENT, "danger", "cross"),),
        viewset=HostViewSet,
    ),
]

SEARCH = [
    SearchKind("host", "hosts", HostViewSet, sequence=40),
    SearchKind(
        "operation",
        "operations",
        OperationViewSet,
        sequence=60,
        label=lambda operation: str(operation.action_type),
        context=lambda operation: str(operation.state),
        text_id=True,
    ),
]

PINS = [Pin("host", "hosts", HostViewSet)]

# The contract's error body, when SHISO itself fails on `/agent/v1/`.
SERVER_ERROR = agent_views.server_error
