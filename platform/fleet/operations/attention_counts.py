"""What operations add to a client's attention count."""

from collections.abc import Iterator

from django.db.models import Q
from rest_framework.request import Request

from base.accounts.list_permissions import list_view
from fleet.operations.api import OperationViewSet
from fleet.operations.models import OperationTarget


def attention_clients(request: Request) -> Iterator[int | None]:
    if view := list_view(request, OperationViewSet):
        operations = view.get_queryset().filter(
            Q(state__in=["waiting_for_approval", "failed", "needs_attention"])
            | Q(state="rejected", principal=request.user)  # the requester must act
        )
        yield from (
            client
            for _, client in OperationTarget.objects.filter(operation__in=operations)
            .values_list("operation_id", "client_id")
            .distinct()
        )
