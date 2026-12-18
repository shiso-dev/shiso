"""The activity ping and the administrators' sign-out limits (decision 0123)."""

from typing import Any, cast

from django.db import transaction
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.api import IsAdministrator
from base.accounts.models import User
from base.accounts.session_timeout import IDLE_MINUTES, MAX_HOURS
from base.audit import services as audit
from base.tenancy.models import PartnerInstallation


class SessionActivityView(APIView):
    """The shell reports that the person typed or clicked. The middleware that runs before this
    view has already moved the last activity forward; an expired session never reaches it."""

    @extend_schema(request=None, responses={204: None})
    def post(self, request: Request) -> Response:
        return Response(status=204)


class AdministratorOr404(IsAdministrator):
    """Everyone else sees no such page."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        allowed = self.allows(request, view)
        if request.user.is_authenticated and not allowed:
            raise Http404
        return allowed


class SessionLimitsSerializer(serializers.Serializer[Any]):
    idle_minutes = serializers.IntegerField(min_value=IDLE_MINUTES[0], max_value=IDLE_MINUTES[1])
    max_hours = serializers.IntegerField(min_value=MAX_HOURS[0], max_value=MAX_HOURS[1])


class SessionLimitsView(APIView):
    permission_classes = [AdministratorOr404]

    @staticmethod
    def installation() -> PartnerInstallation:
        # get_or_create: a flushed test database or a restored dump may lack the seeded row.
        return PartnerInstallation.objects.get_or_create(
            singleton=True, defaults={"name": "SHISO"}
        )[0]

    @staticmethod
    def shown(row: PartnerInstallation) -> dict[str, int]:
        return {"idle_minutes": row.idle_timeout_minutes, "max_hours": row.max_session_hours}

    @extend_schema(responses=SessionLimitsSerializer)
    def get(self, request: Request) -> Response:
        return Response(self.shown(self.installation()))

    @extend_schema(request=SessionLimitsSerializer(partial=True), responses=SessionLimitsSerializer)
    def patch(self, request: Request) -> Response:
        data = SessionLimitsSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        with transaction.atomic():
            row = PartnerInstallation.objects.select_for_update().get(pk=self.installation().pk)
            before = self.shown(row)
            row.idle_timeout_minutes = data.validated_data.get(
                "idle_minutes", before["idle_minutes"]
            )
            row.max_session_hours = data.validated_data.get("max_hours", before["max_hours"])
            after = self.shown(row)
            if after != before:
                row.save(update_fields=["idle_timeout_minutes", "max_session_hours"])
                audit.record(
                    cast(User, request.user),
                    "session_limits.changed",
                    row,
                    detail={
                        "idle_minutes_before": before["idle_minutes"],
                        "idle_minutes_after": after["idle_minutes"],
                        "max_hours_before": before["max_hours"],
                        "max_hours_after": after["max_hours"],
                    },
                )
        return Response(after)
