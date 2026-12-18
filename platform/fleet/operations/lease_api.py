"""POST /api/v1/leases/reconcile: an administrator clears a blocked resource.

It lives on the lease, not on an operation or a discovered resource: a fence is keyed by a
"<type>:<id>" string (a host, an environment) that no model API exposes, and the same resource can
block several operations. The note is required and the change is audited (`lease.reconciled`).
Reconciling never changes an operation's state (decision 0136).
"""

from typing import Any

from django.core.exceptions import ValidationError
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.api import IsAdministrator
from fleet.operations import leases


class LeaseReconcileView(APIView):
    permission_classes = [IsAdministrator]

    @extend_schema(
        request=inline_serializer(
            "LeaseReconcile",
            fields={"resource": serializers.CharField(), "note": serializers.CharField()},
        ),
        responses=inline_serializer(
            "LeaseReconciled",
            fields={"resource": serializers.CharField(), "generation": serializers.IntegerField()},
        ),
    )
    def post(self, request: Request) -> Response:
        data: Any = request.data
        if not isinstance(data, dict) or not all(
            isinstance(data.get(k), str) for k in ("resource", "note")
        ):
            raise ValidationError("Expected {resource, note}.")
        fence = leases.reconcile(request.user, data["resource"], data["note"])  # type: ignore[arg-type]
        return Response({"resource": fence.resource, "generation": fence.generation})
