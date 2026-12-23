"""The activity ping and the administrators' sign-out limits (decision 0123, 0174 point 1)."""

from typing import Any, cast

from django.db import transaction
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts import session_timeout
from base.accounts.api import IsAdministrator
from base.accounts.models import User
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.configuration.values import settings_value

IDLE, MAX = "base.session_idle_minutes", "base.session_max_hours"
EDITABLE = {"idle_minutes": IDLE, "max_hours": MAX}  # the Security page's fields -> setting keys


class SessionTimesSerializer(serializers.Serializer[Any]):
    """`session_timeout.start_data`: Unix seconds on the server's clock, except the two limits."""

    idle_seconds = serializers.IntegerField()
    max_seconds = serializers.IntegerField()
    signed_in_at = serializers.FloatField()
    last_activity = serializers.FloatField()
    server_now = serializers.FloatField()


class SessionActivityView(APIView):
    """The middleware that runs before this view ends an expired session, so one never gets here."""

    @extend_schema(responses=SessionTimesSerializer)
    def get(self, request: Request) -> Response:
        """The caller's own session times. The shell asks at the idle limit, as a background
        request, so that asking does not count as activity."""
        if session_timeout.SIGNED_IN_AT not in request.session:  # a token: reading would start one
            raise PermissionDenied
        return Response(session_timeout.start_data(request), headers={"Cache-Control": "no-store"})

    @extend_schema(request=None, responses={204: None})
    def post(self, request: Request) -> Response:
        """The shell reports that the person typed or clicked. The middleware has already moved the
        last activity forward."""
        return Response(status=204)


class AdministratorOr404(IsAdministrator):
    """Everyone else sees no such page."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        allowed = self.allows(request, view)
        if request.user.is_authenticated and not allowed:
            raise Http404
        return allowed


class SessionLimitsSerializer(serializers.Serializer[Any]):
    # Only an impossible value is refused (0173); the settings store says which.
    idle_minutes = serializers.IntegerField()
    max_hours = serializers.IntegerField()


class RangeSerializer(serializers.Serializer[Any]):
    """What the store says about one field: the suggestion (warns) and the hard range (refuses)."""

    minimum = serializers.IntegerField(allow_null=True)
    maximum = serializers.IntegerField(allow_null=True)
    floor = serializers.IntegerField()
    ceiling = serializers.IntegerField(allow_null=True)
    warning = serializers.CharField()


class SessionLimitsShownSerializer(SessionLimitsSerializer):
    ranges = serializers.DictField(child=RangeSerializer())


class SessionLimitsView(APIView):
    """The sign-out limits are settings (Settings, Configuration); this page edits the same two."""

    permission_classes = [AdministratorOr404]

    @staticmethod
    def shown() -> dict[str, Any]:
        rows = {field: Setting.objects.get(key=key) for field, key in EDITABLE.items()}
        return {
            **{field: int(settings_value(key)) for field, key in EDITABLE.items()},
            "ranges": {
                field: {
                    "minimum": row.minimum,
                    "maximum": row.maximum,
                    "floor": row.floor,
                    "ceiling": row.ceiling,
                    "warning": row.warning_text,
                }
                for field, row in rows.items()
            },
        }

    @extend_schema(responses=SessionLimitsShownSerializer)
    def get(self, request: Request) -> Response:
        return Response(self.shown())

    @extend_schema(
        request=SessionLimitsSerializer(partial=True), responses=SessionLimitsShownSerializer
    )
    def patch(self, request: Request) -> Response:
        data = SessionLimitsSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        rows = {
            field: (Setting.objects.get(key=EDITABLE[field]), str(value))
            for field, value in data.validated_data.items()
        }
        problems: dict[str, list[str]] = {}
        for field, (row, raw) in rows.items():
            try:
                configuration.check(row, raw)
            except ValueError as exc:
                problems[field] = [f"The value {exc}."]
        if problems:
            raise serializers.ValidationError(problems)
        with transaction.atomic():
            for row, raw in rows.values():
                configuration.change(cast(User, request.user), row, raw)
        return Response(self.shown())
