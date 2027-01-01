"""JSON API under /api/v1/. Session or API-token auth; administrator-only except /roles.

Also the people, service-account and API-token endpoints (administrator only).
"""

from collections.abc import Mapping
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail, NotAuthenticated
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.views import exception_handler as drf_exception_handler

from base.accounts import action_checks, person_permissions, role_levels, services
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.list_views import ListAPIView
from base.accounts.models import ApiToken, Grant, Role, User
from base.accounts.read_api import (
    UserSerializer,
    access_words,
    display_name,
)
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.unique_words import taken_in_database
from base.view_engine.looks import look


def exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """Service-level ValidationError and a taken unique value become a 400 instead of a 500, and a
    missing value is asked for in a person's words. A request of nobody signed in carries a code,
    so the web app goes to sign-in instead of saying "not found"."""
    if isinstance(exc, IntegrityError) and (said := taken_in_database(exc, context.get("view"))):
        exc = serializers.ValidationError(said)
    if isinstance(exc, DjangoValidationError):
        exc = serializers.ValidationError(
            exc.message_dict if hasattr(exc, "error_dict") else exc.messages
        )
    if isinstance(exc, serializers.ValidationError):
        exc.detail = _say_required(exc.detail)
    response = drf_exception_handler(exc, context)
    if response is not None and isinstance(exc, NotAuthenticated):
        response.data["code"] = "not_signed_in"
    return response


def _say_required(detail: Any) -> Any:
    """DRF's "may not be null" is a programmer's sentence: to a person the field is required. A
    field's own words ("Choose a client.") stay."""
    if isinstance(detail, dict):
        return {name: _say_required(value) for name, value in detail.items()}
    if isinstance(detail, list):
        return [_say_required(value) for value in detail]
    if detail == serializers.Field.default_error_messages["null"]:
        return ErrorDetail(str(serializers.Field.default_error_messages["required"]), "required")
    return detail


class IsAdministrator(BasePermission):
    def allows(self, request: Request, view: APIView) -> bool:
        return services.is_administrator(request.user)  # type: ignore[arg-type]

    def has_permission(self, request: Request, view: APIView) -> bool:
        allowed = self.allows(request, view)
        if not allowed:
            self.audit_denial(request, view)
        return allowed

    def audit_denial(self, request: Request, view: APIView) -> None:
        if request.user.is_authenticated:  # this gate runs before the services
            endpoint = request.path
            if len(endpoint) > 64:
                match = request.resolver_match
                endpoint = (match.view_name if match else type(view).__name__)[:64]
            audit.record(
                request.user,
                "api.denied",
                ("endpoint", endpoint),
                outcome=AuditEvent.Outcome.DENIED,
                detail={"method": request.method},
            )


class GrantSerializer(ActionSerializer[Grant]):
    role = serializers.SlugRelatedField(slug_field="key", queryset=Role.objects.all())
    user_display_name = serializers.SerializerMethodField()
    role_name = serializers.CharField(source="role.name", read_only=True)
    scope_label = serializers.CharField(read_only=True)
    expired = serializers.BooleanField(read_only=True)

    def get_user_display_name(self, obj: Grant) -> str:
        return display_name(obj.user)

    def get_actions(self, obj: Grant) -> dict[str, dict[str, Any]]:
        return actions(delete=action_checks.check_delete_grant(self.authority, obj))

    class Meta:
        model = Grant
        fields = [
            "id", "user", "role", "client", "project", "environment",
            "only_added", "expires_at", "created_at", "created_by", "actions", "user_display_name",
            "role_name", "scope_label", "expired",
        ]  # fmt: skip
        read_only_fields = ["id", "created_at", "created_by"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if sum(attrs.get(k) is not None for k in ("client", "project", "environment")) > 1:
            raise serializers.ValidationError("Set at most one of client, project, environment.")
        return attrs


class InvitationSerializer(serializers.Serializer[Any]):
    email = serializers.EmailField()
    username = serializers.CharField(max_length=150)


class RoleSerializer(ActionSerializer[Role]):
    capabilities = serializers.SerializerMethodField()

    class Meta:
        model = Role
        fields = ["key", "name", "capabilities", "actions"]

    def get_capabilities(self, role: Role) -> dict[str, str]:
        return role_levels.read_levels(role)


class RolesView(ListAPIView):
    serializer_class = RoleSerializer
    ordering = ("pk",)
    ordering_fields = ("key", "name")
    search_fields = ("key", "name")
    filter_text = {"key": "key"}

    def get_queryset(self) -> Any:
        return Role.objects.prefetch_related("capabilities")


def grant_queryset(grants: Any = None) -> Any:
    return action_checks.with_revoke_state(
        (Grant.objects.all() if grants is None else grants).select_related(
            "role", "user", "client", "project", "environment"
        )
    )


class PermissionLineSerializer(serializers.Serializer[Any]):
    grant = serializers.IntegerField()
    role = serializers.CharField()
    role_level = serializers.CharField()
    effective_level = serializers.CharField()
    reason = serializers.CharField(required=False)  # why the role's level does not count here


class PermissionChoiceSerializer(serializers.Serializer[Any]):
    value = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    description = serializers.CharField()


class PermissionRowSerializer(serializers.Serializer[Any]):
    capability = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    help = serializers.CharField()
    override = serializers.CharField(allow_null=True)
    differs = serializers.BooleanField()
    lines = PermissionLineSerializer(many=True)
    choices = PermissionChoiceSerializer(many=True)


class PermissionLevelSerializer(serializers.Serializer[Any]):
    level = serializers.CharField()


def _grant_lines(holder: User, context: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The access lines on the record of a person or a service account."""
    rows = grant_queryset().filter(user=holder).order_by("id")
    return [GrantSerializer(g, context=context).data for g in rows]


class PersonSerializer(UserSerializer):
    """One person and their access: the record page of People and access."""

    two_step = serializers.SerializerMethodField()
    grants = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()

    class Meta(UserSerializer.Meta):
        fields = [
            *UserSerializer.Meta.fields,
            "first_name",
            "last_name",
            "two_step",
            "grants",
            "permissions",
        ]
        read_only_fields = [
            f for f in fields if f not in ("username", "email", "first_name", "last_name")
        ]
        extra_kwargs = {"email": {"required": True, "allow_blank": False}}

    def get_two_step(self, obj: User) -> str:
        return "On" if services.has_totp(obj) else "Not set up"

    def get_grants(self, obj: User) -> list[dict[str, Any]]:
        return _grant_lines(obj, self.context)

    @extend_schema_field(PermissionRowSerializer(many=True))
    def get_permissions(self, obj: User) -> list[dict[str, Any]]:
        return person_permissions.permissions_of(obj)


class ServiceAccountSerializer(ActionSerializer[User]):
    # The names the New form sends, the same as `ServiceAccountCreateSerializer` takes.
    name = serializers.CharField(source="username", max_length=140)
    owner = serializers.PrimaryKeyRelatedField(
        source="service_account_owner",
        queryset=User.objects.filter(is_service_account=False),
    )
    owner_name = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    access = serializers.SerializerMethodField()

    def get_access(self, obj: User) -> str:
        return access_words(obj)

    def get_owner_name(self, obj: User) -> str:
        owner = obj.service_account_owner
        return display_name(owner) if owner else ""

    def get_status(self, obj: User) -> str:
        said = obj.account_status
        return "Inactive" if said == "Account inactive" else said  # the row is the account

    def get_actions(self, obj: User) -> dict[str, dict[str, Any]]:
        return actions(deactivate=action_checks.check_deactivate(self.authority, obj))

    class Meta:
        model = User
        fields = [
            "id", "username", "service_account_owner", "is_active", "date_joined", "actions",
            "name", "owner", "owner_name", "status", "access",
        ]  # fmt: skip
        read_only_fields = ["id", "username", "service_account_owner", "is_active", "date_joined"]


class ServiceAccountDetailSerializer(ServiceAccountSerializer):
    """One account and its access: the record page."""

    grants = serializers.SerializerMethodField()

    class Meta(ServiceAccountSerializer.Meta):
        fields = [*ServiceAccountSerializer.Meta.fields, "grants"]

    def get_grants(self, obj: User) -> list[dict[str, Any]]:
        return _grant_lines(obj, self.context)


class ServiceAccountCreateSerializer(serializers.Serializer[Any]):
    name = serializers.CharField(max_length=140)
    owner = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(is_service_account=False)
    )


class ApiTokenCreateSerializer(serializers.Serializer[Any]):
    expires_at = serializers.DateTimeField(required=False)  # default 90 days, at most 365


class ApiTokenSerializer(ActionSerializer[ApiToken]):
    status = serializers.CharField(read_only=True)
    status_look = serializers.SerializerMethodField()

    def get_status_look(self, obj: ApiToken) -> dict[str, str]:
        return look("accounts.ApiToken", "status", obj.status)

    def get_actions(self, obj: ApiToken) -> dict[str, dict[str, Any]]:
        return actions(revoke=action_checks.check_revoke_token(self.authority, obj))

    class Meta:
        model = ApiToken
        fields = [
            "id", "service_account", "prefix", "created_at", "created_by",
            "expires_at", "last_used_at", "revoked_at", "actions", "status", "status_look",
        ]  # fmt: skip
        read_only_fields = fields


class ApiTokenIssuedSerializer(ApiTokenSerializer):
    token = serializers.CharField()

    class Meta(ApiTokenSerializer.Meta):
        fields = [*ApiTokenSerializer.Meta.fields, "token"]
