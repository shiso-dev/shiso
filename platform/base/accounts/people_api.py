"""People, grants, invitations, roles, service accounts and API tokens on the generic model API.

Every model here is administrator-only through its access rows (`security/ir.model.access.csv`):
a person without read is refused with a 403 before any lookup (and a refused write is audited),
then the record rules and the services decide the rest. The services keep refusing a state (last
administrator, yourself, a revoked token) as a 400, as before, and write their own denial rows,
so those actions run with `atomic=False`.

A secret (a token or an invitation link) exists only in the response that creates it; the
idempotency record keeps it encrypted, and no read serializer has a field for it.
"""

from functools import reduce
from operator import or_
from typing import Any

from django.conf import settings
from django.db.models import CharField, Exists, OuterRef, Q, Value
from django.db.models.functions import Concat
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts import action_checks, person_permissions, services
from base.accounts import action_reasons as reasons
from base.accounts.api import (
    ApiTokenCreateSerializer,
    ApiTokenIssuedSerializer,
    ApiTokenSerializer,
    GrantSerializer,
    InvitationSerializer,
    PermissionLevelSerializer,
    PersonSerializer,
    ServiceAccountCreateSerializer,
    ServiceAccountDetailSerializer,
    ServiceAccountSerializer,
    grant_queryset,
)
from base.accounts.authority import visible_clients, visible_environments, visible_projects
from base.accounts.idempotency import idempotent
from base.accounts.models import AccountToken, ApiToken, Grant, User, hash_token
from base.accounts.models.grant import ONLY_ADDED
from base.accounts.read_api import (
    NO_ACCESS,
    STATUS_ROWS,
    PendingInvitationSerializer,
    UserSerializer,
    people,
)
from base.accounts.role_settings import RoleSettingsSerializer
from base.accounts.scoping import authority_of
from base.view_engine.filters import keys_named
from base.view_engine.model_api import ModelAction, ModelAPI, RetiredRule, model_viewset


def _service_account(pk: int) -> User:
    return get_object_or_404(User, pk=pk, is_service_account=True)


# --- people --------------------------------------------------------------------------------


def person_data(request: Request, pk: int) -> dict[str, Any]:
    return dict(PersonSerializer(people().get(pk=pk), context={"request": request}).data)


def _link_answer(person: User, raw: str) -> Response:
    """The link, shown once, and until when it works (the setting at the time it was made)."""
    expires_at = AccountToken.objects.values_list("expires_at", flat=True).get(
        token_hash=hash_token(raw)
    )
    return Response(
        {
            "user": person.pk,
            "activation_url": f"{settings.SHISO_BASE_URL}/invite/{raw}",
            "expires_at": expires_at,
        },
        status=status.HTTP_201_CREATED,
        headers={"Cache-Control": "no-store"},
    )


def run_send_invitation(request: Request, person: User, data: dict[str, Any]) -> Response:
    raw = services.invite_person(request.user, person)  # type: ignore[arg-type]
    return _link_answer(person, raw)


def run_reset_sign_in(request: Request, person: User, data: dict[str, Any]) -> Response:
    raw = services.reset_sign_in(request.user, person)  # type: ignore[arg-type]
    return _link_answer(person, raw)


def run_sign_out_everywhere(request: Request, person: User, data: dict[str, Any]) -> dict[str, Any]:
    services.sign_out_everywhere(request.user, person)  # type: ignore[arg-type]
    return person_data(request, person.pk)


def run_deactivate(request: Request, person: User, data: dict[str, Any]) -> dict[str, Any]:
    services.deactivate_person(request.user, person)  # type: ignore[arg-type]
    return person_data(request, person.pk)


def run_reactivate(request: Request, person: User, data: dict[str, Any]) -> dict[str, Any]:
    services.reactivate_person(request.user, person)  # type: ignore[arg-type]
    return person_data(request, person.pk)


class SetPermissionArguments(PermissionLevelSerializer):
    capability = serializers.SlugField()


class ClearPermissionArguments(serializers.Serializer[Any]):
    capability = serializers.SlugField()


def run_set_permission(request: Request, person: User, data: dict[str, Any]) -> dict[str, Any]:
    person_permissions.set_override(
        request.user,  # type: ignore[arg-type]
        person,
        data["capability"],
        data["level"],
    )
    return person_data(request, person.pk)


def run_clear_permission(request: Request, person: User, data: dict[str, Any]) -> dict[str, Any]:
    person_permissions.clear_override(request.user, person, data["capability"])  # type: ignore[arg-type]
    return person_data(request, person.pk)


def _person_action(key: str, run: Any, **extra: Any) -> ModelAction:
    return ModelAction(key=key, run=run, atomic=False, **extra)


def _person_holds(request: Request, word: str) -> Q:
    return Q(
        *((f"{name}__icontains", word) for name in ("first_name", "last_name", "username")),
        _connector=Q.OR,
    )


def _access_holds(request: Request, word: str) -> Q:
    """The Access column reads "<role>", "<role> on <name> (<kind>)" or "<role>, only what they
    add" for each live grant. A name is matched only where the reader may see the record."""
    ctx = authority_of(request)
    live = Grant.objects.filter(
        Q(expires_at=None) | Q(expires_at__gt=timezone.now()), user=OuterRef("pk")
    )
    found = Q(Exists(live.filter(role__name__icontains=word)))
    for kind, rows in (
        ("client", visible_clients(ctx)),
        ("project", visible_projects(ctx)),
        ("environment", visible_environments(ctx)),
    ):
        shown = Concat(
            "role__name", Value(" on "), f"{kind}__name", Value(f" ({kind})"),
            output_field=CharField(),
        )  # fmt: skip
        named = live.filter(**{f"{kind}__in": rows}).annotate(shown=shown)
        found |= Q(Exists(named.filter(shown__icontains=word)))
    added = live.filter(only_added=True).annotate(
        shown=Concat("role__name", Value(f", {ONLY_ADDED.lower()}"), output_field=CharField())
    )
    found |= Q(Exists(added.filter(shown__icontains=word)))
    if word.casefold() in NO_ACCESS.casefold():
        found |= Q(~Exists(live))
    return found


def _status_holds(request: Request, word: str) -> Q:
    words = keys_named(word, {key: key for key in STATUS_ROWS})
    return reduce(or_, (STATUS_ROWS[key] for key in words), Q(pk__in=[]))


USER_API = ModelAPI(
    model="accounts.User",
    prepare=lambda rows, ctx, action: people(rows),
    list_serializer=UserSerializer,
    detail_serializer=PersonSerializer,
    patch_only=True,
    grouped=False,
    # Deactivated people (not pending invitations) leave the list until the Inactive filter asks.
    retired=(RetiredRule("is_archived"), RetiredRule("inactive", list_only=True)),
    actions=(
        _person_action("send_invitation", run_send_invitation),
        _person_action("send_invitation_again", run_send_invitation),
        _person_action("deactivate", run_deactivate),
        _person_action("reset_sign_in", run_reset_sign_in),
        _person_action("sign_out_everywhere", run_sign_out_everywhere),
        _person_action("reactivate", run_reactivate),
        _person_action("set_permission", run_set_permission, arguments=SetPermissionArguments),
        _person_action(
            "clear_permission", run_clear_permission, arguments=ClearPermissionArguments
        ),
    ),
    filter_params={
        "is_active": "is_active",
        "inactive": "inactive",
        "is_archived": "is_archived",
        "two_step_missing": "two_step_missing",
        "pending_invitation": "pending_invitation",
    },
    ordering_fields=("id", "username", "name"),
    search_fields=(
        "display_name",
        "username",
        "first_name",
        "last_name",
        "email",
        "access",
        "status",
    ),  # fmt: skip
    search_words={
        "display_name": _person_holds,
        "access": _access_holds,
        "status": _status_holds,
    },
)


@extend_schema(request=PersonSerializer, responses={201: PersonSerializer})
@idempotent()
def create_person(self: Any, request: Request, **kwargs: Any) -> Response:
    """Create a person who is not active and has no invitation yet."""
    data = PersonSerializer(data=request.data, context={"request": request})
    data.is_valid(raise_exception=True)
    v = data.validated_data
    user = services.create_person(
        request.user,  # type: ignore[arg-type]
        v["email"],
        v["username"],
        v.get("first_name", ""),
        v.get("last_name", ""),
    )
    return Response(person_data(request, user.pk), status=status.HTTP_201_CREATED)


def update_person(self: Any, serializer: Any) -> None:
    person = services.update_person(
        self.request.user, serializer.instance, dict(serializer.validated_data)
    )
    serializer.instance = people().get(pk=person.pk)


UserViewSet = model_viewset(USER_API, create=create_person, perform_update=update_person)


# --- grants --------------------------------------------------------------------------------

GRANT_API = ModelAPI(
    model="accounts.Grant",
    prepare=lambda rows, ctx, action: grant_queryset(rows),
    list_serializer=GrantSerializer,
    detail_serializer=GrantSerializer,
    delete_only=True,
    declared=False,
    grouped=False,
    filter_params={
        "user": "user_id",
        "client": "client_id",
        "project": "project_id",
        "environment": "environment_id",
    },
    ordering_fields=("id", "created_at", "user_id"),
    search_fields=("role__key",),
)


@extend_schema(request=GrantSerializer, responses={201: GrantSerializer})
@idempotent()
def create_grant(self: Any, request: Request, **kwargs: Any) -> Response:
    data = GrantSerializer(data=request.data, context={"request": request})
    data.is_valid(raise_exception=True)
    v = data.validated_data
    grant = services.create_grant(
        request.user,  # type: ignore[arg-type]
        v["user"],
        v["role"],
        v.get("client") or v.get("project") or v.get("environment"),
        v.get("expires_at"),
        v.get("only_added", False),
    )
    return Response(
        GrantSerializer(grant, context={"request": request}).data, status=status.HTTP_201_CREATED
    )


def revoke_grant(self: Any, grant: Grant) -> None:
    services.revoke_grant(self.request.user, grant)


GrantViewSet = model_viewset(
    GRANT_API, standalone=True, create=create_grant, perform_destroy=revoke_grant
)


# --- invitations (people who were invited and have not yet set a password) ---------------------

INVITATION_API = ModelAPI(
    model="accounts.Invitation",
    list_serializer=PendingInvitationSerializer,
    detail_serializer=PendingInvitationSerializer,
    list_only=True,
    declared=False,
    grouped=False,
    ordering_fields=("id", "created_at", "expires_at"),
    search_fields=("user__username", "user__email"),
)


@extend_schema(
    request=InvitationSerializer,
    responses={
        201: inline_serializer(
            "InvitationCreated",
            fields={
                "user": serializers.IntegerField(),
                "username": serializers.CharField(),
                "activation_url": serializers.URLField(),
            },
        )
    },
)
@idempotent()
def create_invitation(self: Any, request: Request, **kwargs: Any) -> Response:
    data = InvitationSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    user, raw = services.create_invitation(
        request.user,  # type: ignore[arg-type]
        data.validated_data["email"],
        data.validated_data["username"],
    )
    return Response(
        {
            "user": user.pk,
            "username": user.username,
            "activation_url": f"{settings.SHISO_BASE_URL}/invite/{raw}",
        },
        status=status.HTTP_201_CREATED,
        headers={"Cache-Control": "no-store"},
    )


InvitationViewSet = model_viewset(INVITATION_API, standalone=True, create=create_invitation)


# --- roles: the levels each role gives (the role settings) -------------------------------------

ROLE_API = ModelAPI(
    model="accounts.Role",
    prepare=lambda rows, ctx, action: rows.prefetch_related("capabilities"),
    list_serializer=RoleSettingsSerializer,
    detail_serializer=RoleSettingsSerializer,
    patch_only=True,
    creates=False,
    grouped=False,
    ordering=("pk",),
    ordering_fields=("key", "name"),
    search_fields=("key", "name"),
)
RoleViewSet = model_viewset(ROLE_API)


# --- service accounts -------------------------------------------------------------------------

SERVICE_ACCOUNT_API = ModelAPI(
    model="accounts.ServiceAccount",
    # The rows grant write for the deactivate action; editing and deleting stay refused.
    edit=lambda ctx, obj: reasons.READ_ONLY,
    delete=lambda ctx, obj: reasons.READ_ONLY,
    list_serializer=ServiceAccountSerializer,
    detail_serializer=ServiceAccountDetailSerializer,
    prepare=lambda rows, ctx, action: (
        rows.select_related("service_account_owner")
        .prefetch_related(
            "grants__role", "grants__client", "grants__project", "grants__environment"
        )
        .annotate(  # what the search by owner reads: every name the owner goes by
            owner_name=Concat(
                "service_account_owner__first_name",
                Value(" "),
                "service_account_owner__last_name",
                Value(" "),
                "service_account_owner__username",
            )
        )
    ),
    grouped=False,
    actions=(
        ModelAction(
            key="deactivate",
            run=lambda request, sa, data: _deactivate_service_account(request, sa),
            atomic=False,
        ),
    ),
    filter_params={"owner": "service_account_owner_id", "is_active": "is_active"},
    ordering_fields=("id", "username", "date_joined"),
    search_fields=("name", "owner_name", "access"),
    search_words={
        "name": lambda request, word: Q(username__icontains=word),
        "access": _access_holds,
    },
)


def _deactivate_service_account(request: Request, sa: User) -> Response:
    services.deactivate_service_account(request.user, sa)  # type: ignore[arg-type]
    return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    request=ServiceAccountCreateSerializer, responses={201: ServiceAccountDetailSerializer}
)
@idempotent()
def create_service_account(self: Any, request: Request, **kwargs: Any) -> Response:
    data = ServiceAccountCreateSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    sa = services.create_service_account(
        request.user,  # type: ignore[arg-type]
        data.validated_data["owner"],
        data.validated_data["name"],
    )
    return Response(
        ServiceAccountDetailSerializer(sa, context={"request": request}).data,
        status=status.HTTP_201_CREATED,
    )


ServiceAccountViewSet = model_viewset(SERVICE_ACCOUNT_API, create=create_service_account)


# --- API tokens ---------------------------------------------------------------------------------

API_TOKEN_API = ModelAPI(
    model="accounts.ApiToken",
    list_serializer=ApiTokenSerializer,
    detail_serializer=ApiTokenSerializer,
    # `status` reads the account and its owner
    prepare=lambda rows, ctx, action: rows.select_related("service_account__service_account_owner"),
    delete=action_checks.check_revoke_token,
    delete_only=True,
    declared=False,
    grouped=False,
    filter_params={"service_account": "service_account_id", "created_by": "created_by_id"},
    ordering_fields=("id", "prefix", "created_at", "expires_at"),
    search_fields=("prefix",),
)


class IssueTokenSerializer(ApiTokenCreateSerializer):
    service_account = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(is_service_account=True)
    )


@extend_schema(request=IssueTokenSerializer, responses={201: ApiTokenIssuedSerializer})
@idempotent()
def issue_token(self: Any, request: Request, **kwargs: Any) -> Response:
    data = IssueTokenSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    account = data.validated_data["service_account"]
    token, raw = services.issue_api_token(
        request.user,  # type: ignore[arg-type]
        account,
        data.validated_data.get("expires_at"),
    )
    return Response(
        {**ApiTokenSerializer(token, context={"request": request}).data, "token": raw},
        status=status.HTTP_201_CREATED,
        headers={"Cache-Control": "no-store"},
    )


def revoke_token(self: Any, token: ApiToken) -> None:
    services.revoke_api_token(self.request.user, token)


ApiTokenViewSet = model_viewset(
    API_TOKEN_API,
    standalone=True,
    create=issue_token,
    perform_destroy=revoke_token,
)
