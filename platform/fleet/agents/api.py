"""Administrator API for hosts and enrolment tokens under /api/v1/ (session or API-token auth).

Hosts are partner-level infrastructure. Reading them follows `discover_hosts` (decision 0049);
adding, editing and enrolling them follows `add_servers` (decision 0117); revoking is
administrator-only. Anyone else gets 403, whatever client they belong to. Agent endpoints are in
`fleet.controllers.agent_views`.
"""

from collections.abc import Callable
from functools import cache, cached_property
from typing import Any, cast
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet
from django.utils.dateformat import format as format_date
from django.utils.timezone import localtime
from drf_spectacular.utils import extend_schema, extend_schema_field, inline_serializer
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts import action_reasons as reasons
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import AuthorityContext
from base.accounts.idempotency import idempotent
from base.accounts.models import User
from base.accounts.scoping import Conflict, authority_of
from base.configuration.record_settings import RecordSettings
from base.view_engine.model_api import Check, ModelAction, ModelAPI, model_viewset
from fleet.agents import action_checks, protocol, services
from fleet.agents.access import may_add_servers
from fleet.agents.models import Agent, Host
from fleet.operations import services as operations

SKEW_WARNING_SECONDS = 30  # agent-v1.md section 12
EDITABLE = ("name", "location", "provider")


def _permissions(agent: Agent, current: Callable[[], str | None] | None) -> str:
    """What the agent says of the server's yes; "" when it never said."""
    if agent.server_keys is None:
        return ""
    if not agent.server_keys:
        return "monitoring"
    key = (current or Agent.approval_key)()  # looked up now: a module extends it
    return "allowed" if key is None or key in agent.server_keys else "key_outdated"


def _agent_summary(
    agent: Agent | None, current: Callable[[], str | None] | None = None
) -> dict[str, Any] | None:
    if agent is None:
        return None
    skew = round(agent.clock_skew_ms / 1000)
    return {
        "id": str(agent.pk),
        "status": services.agent_status(agent),
        "agent_version": agent.agent_version,
        "protocol": {"min": agent.protocol_min, "max": agent.protocol_max},
        "mutations_allowed": protocol.can_mutate(agent.protocol_min, agent.protocol_max),
        "last_seen": agent.last_seen,
        "clock_skew_seconds": skew,
        "clock_skew_warning": abs(skew) >= SKEW_WARNING_SECONDS,
        "wrong_host": agent.wrong_host,
        "permissions": _permissions(agent, current),
        "unfinished": len(agent.unfinished),
    }


def latest_agent(host: Host) -> Agent | None:
    # the one active agent, else (revoked host) the most recent one
    agents = sorted(host.agents.all(), key=lambda a: (a.revoked_at is None, a.created_at))
    return agents[-1] if agents else None


class HostSerializer(ActionSerializer[Host]):
    agent = serializers.SerializerMethodField()
    # Derived from the adopted resources, never typed (filled by discovery). `client` is null
    # unless exactly one client is behind the server and the caller may see it.
    client = serializers.IntegerField(source="client_shown", read_only=True, allow_null=True)
    client_name = serializers.CharField(read_only=True)
    resource_count = serializers.IntegerField(read_only=True)
    last_heartbeat = serializers.SerializerMethodField()
    agent_version = serializers.SerializerMethodField()
    agent_key_since = serializers.SerializerMethodField()
    replaced_key_used = serializers.SerializerMethodField()
    card_status = serializers.SerializerMethodField()
    state_label = serializers.SerializerMethodField()
    place = serializers.SerializerMethodField()

    def get_actions(self, obj: Host) -> dict[str, dict[str, Any]]:
        may_add = may_add_servers(self.context["request"].user)
        return actions(
            edit=action_checks.check_edit(may_add),
            enroll=action_checks.check_enroll(may_add, self.authority.is_administrator, obj),
            revoke=action_checks.check_revoke(self.authority, obj),
            scan=action_checks.check_scan(self.authority, obj),
        )

    class Meta:
        model = Host
        fields = [
            "id", "name", "machine_id", "location", "provider", "state", "created_by",
            "created_at", "enrolled_at", "revoked_at", "agent", "client", "client_name",
            "resource_count", "last_heartbeat", "agent_version", "agent_key_since",
            "replaced_key_used", "card_status", "state_label", "place", "actions",
        ]  # fmt: skip
        read_only_fields = [name for name in fields if name not in EDITABLE]

    @extend_schema_field(
        inline_serializer(
            "AgentSummary",
            fields={
                "id": serializers.UUIDField(),
                "status": serializers.ChoiceField(
                    choices=["online", "stale", "revoked", "never_seen"]
                ),
                "agent_version": serializers.CharField(allow_blank=True),
                "protocol": inline_serializer(
                    "ProtocolRange",
                    fields={
                        "min": serializers.IntegerField(),
                        "max": serializers.IntegerField(),
                    },
                ),
                "mutations_allowed": serializers.BooleanField(),
                "last_seen": serializers.DateTimeField(allow_null=True),
                "clock_skew_seconds": serializers.IntegerField(),
                "clock_skew_warning": serializers.BooleanField(),
                "wrong_host": serializers.BooleanField(),
                "permissions": serializers.ChoiceField(
                    choices=["allowed", "monitoring", "key_outdated"], allow_blank=True
                ),
                "unfinished": serializers.IntegerField(),
            },
            allow_null=True,
        )
    )
    def get_agent(self, host: Host) -> dict[str, Any] | None:
        return _agent_summary(latest_agent(host), self._approval_key)

    @cached_property
    def _approval_key(self) -> Callable[[], str | None]:
        return cache(Agent.approval_key)  # read once for a whole list, and only if it is needed

    @extend_schema_field(serializers.DateTimeField(allow_null=True))
    def get_last_heartbeat(self, host: Host) -> str | None:
        return self._agent_time(host, "last_seen")

    @extend_schema_field(serializers.DateTimeField(allow_null=True))
    def get_agent_key_since(self, host: Host) -> str | None:
        return self._agent_time(host, "key_set_at")

    @extend_schema_field(serializers.DateTimeField(allow_null=True))
    def get_replaced_key_used(self, host: Host) -> str | None:
        return self._agent_time(host, "replaced_key_used_at")

    @staticmethod
    def _agent_time(host: Host, field: str) -> str | None:
        time = getattr(latest_agent(host), field, None)
        return serializers.DateTimeField().to_representation(time) if time else None

    def get_agent_version(self, host: Host) -> str:
        agent = latest_agent(host)
        return agent.agent_version if agent else ""

    def get_place(self, host: Host) -> str:
        return ", ".join(part for part in (host.location, host.provider) if part)

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_card_status(self, host: Host) -> list[str]:
        return [services.host_status(host)]

    def get_state_label(self, host: Host) -> str:
        return services.host_word(host)


# what `_permissions` finds, in the words of the server's page
PERMISSION_WORDS = {
    "allowed": "Operations allowed",
    "monitoring": "Monitoring only",
    "key_outdated": "Has an old key of SHISO",
}
NEXT_FOR_OLD_KEY = "Choose Allow operations… in the gear menu."


class HostDetailSerializer(RecordSettings, HostSerializer):
    """The server's own page and what saves it. Whoever may add servers edits one, but only an
    administrator its settings."""

    agent_permissions = serializers.SerializerMethodField()

    class Meta(HostSerializer.Meta):
        fields = [*HostSerializer.Meta.fields, "agent_permissions"]

    def get_agent_permissions(self, host: Host) -> str | None:
        agent = latest_agent(host)
        if agent is None or agent.revoked_at is not None:
            return None  # a server that waits to enrol has no such field
        said = _permissions(agent, self._approval_key)
        words = PERMISSION_WORDS.get(said, "Not reported yet")
        if said == "key_outdated":
            return f"{words}. {NEXT_FOR_OLD_KEY}"
        if said != "allowed" or agent.server_keys_since is None:
            return words
        return f"{words} since {format_date(localtime(agent.server_keys_since), 'j F Y')}"


class HostCreateSerializer(serializers.Serializer[Any]):
    name = serializers.CharField(max_length=140)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    provider = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")


def not_a_service_account(operation: str) -> Check:
    """The rows give a service account of an administrator the same answer as the administrator;
    a service account never adds or edits servers (decision 0117)."""

    def check(ctx: AuthorityContext, host: Host | None) -> str | None:
        if ctx.user().is_service_account:
            return reasons.not_allowed(operation, "agents.Host")
        return None

    return check


def run_enrollment_token(request: Request, host: Host, data: dict[str, Any]) -> Response:
    token, raw = services.issue_enrollment_token(request.user, host)  # type: ignore[arg-type]
    # The raw token exists only in this response (the idempotency record keeps it encrypted); no
    # read ever shows it again. The installer uses `token` and `platform_url`.
    return Response(
        {
            "host": host.pk,
            "token": raw,
            "expires_at": token.expires_at,
            "platform_url": settings.SHISO_BASE_URL,
            "release_key": services.pinned_release_key(),
            "approval_key": Agent.approval_key(),
        },
        status=status.HTTP_201_CREATED,
        headers={"Cache-Control": "no-store"},
    )


def run_revoke(request: Request, host: Host, data: dict[str, Any]) -> dict[str, Any]:
    revoked = services.revoke_host(request.user, host)  # type: ignore[arg-type]
    fresh = HOST_API.rows(authority_of(request)).get(pk=revoked.pk)
    return dict(HostSerializer(fresh, context={"request": request}).data)


def run_scan(request: Request, host: Host, data: dict[str, Any]) -> dict[str, Any]:
    """A scan is an ordinary `host.discover` operation, the one the 15-minute re-scan starts.
    The server's row is locked first, so two requests at the same moment start one scan."""
    Host.objects.select_for_update().get(pk=host.pk)
    if action_checks.open_scans().filter(target_host=host).exists():
        raise Conflict(reasons.SCAN_RUNNING)
    operation, _ = operations.create_operation(
        cast(User, request.user), action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": host.pk}], idempotency_key=f"scan:{host.pk}:{uuid4()}",
    )  # fmt: skip
    fresh = HOST_API.rows(authority_of(request)).get(pk=host.pk)
    data = HostSerializer(fresh, context={"request": request}).data
    return {**data, "operation": str(operation.pk)}  # so that the message can lead there


HOST_API = ModelAPI(
    model="agents.Host",
    prepare=lambda rows, ctx, action: action_checks.with_open_scan(Host.shape(rows, ctx)),
    list_serializer=HostSerializer,
    detail_serializer=HostDetailSerializer,
    create=not_a_service_account("create"),
    edit=not_a_service_account("write"),
    patch_only=True,
    actions=(
        ModelAction(
            key="enrollment-tokens",
            check=not_a_service_account("create"),
            run=run_enrollment_token,
            operation="create",
        ),
        ModelAction(key="revoke", run=run_revoke, operation="unlink"),
        # Whoever runs scans reads servers: the read row, then the scan permission and state.
        ModelAction(key="scan", check=action_checks.check_scan, run=run_scan, operation="read"),
    ),
    filter_params={"created_by": "created_by_id", "client": "client_group"},
    filter_text={"state": "state", "location": "location", "provider": "provider"},
    ordering_fields=("id", "name", "state", "created_at", "location", "provider"),
    search_fields=("name", "machine_id", "location", "provider", "client_name"),
)


@extend_schema(request=HostCreateSerializer, responses={201: HostSerializer})
@idempotent()
def create_host(self: Any, request: Request, **kwargs: Any) -> Response:
    # What this person may not set is refused, with one answer whether or not it exists.
    self.get_serializer(data=request.data).refuse_new(request.data)
    data = HostCreateSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    host = services.create_host(request.user, **data.validated_data)  # type: ignore[arg-type]
    fresh = self.get_queryset().get(pk=host.pk)
    return Response(
        HostSerializer(fresh, context={"request": request}).data, status=status.HTTP_201_CREATED
    )


def perform_update(self: Any, serializer: Any) -> None:
    host, changes = serializer.instance, dict(serializer.validated_data)
    if serializer.own_settings:
        with transaction.atomic():
            serializer.lock(host)
            if changes:
                services.update_host(self.request.user, host, changes)
            serializer.save_settings(host)
    else:  # without a transaction around it, so that a refusal keeps its audit row
        services.update_host(self.request.user, host, changes)
    serializer.instance = self.get_queryset().get(pk=host.pk)


def grouping_queryset(self: Any, queryset: QuerySet[Host]) -> QuerySet[Host]:
    # The plain rebuild would lose the annotations the client group is made of.
    return cast(
        QuerySet[Host], self.scoped_queryset(self.authority).filter(pk__in=queryset.values("pk"))
    )


HostViewSet = model_viewset(
    HOST_API, create=create_host, perform_update=perform_update, grouping_queryset=grouping_queryset
)
