"""Base viewset for client-owned data: every query goes through the caller's AuthorityContext.

A subclass implements `scoped_queryset(ctx)`; `get_queryset` and `queryset` cannot be overridden
or set, so list, detail, update and delete (and any custom or bulk action that calls
`get_queryset`/`get_object`) only ever see rows the principal may see. Out-of-scope detail
requests are 404, never 403. Writes need an administrator: `create` is refused up front (403),
detail writes are refused after the scoped lookup, so an out-of-scope object stays 404.
"""

from typing import Any, ClassVar

from django.core.exceptions import ImproperlyConfigured
from django.db.models import QuerySet
from django.db.models.deletion import ProtectedError
from django.http import HttpRequest
from rest_framework import mixins
from rest_framework.exceptions import APIException
from rest_framework.permissions import SAFE_METHODS
from rest_framework.request import Request
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet

from base.accounts import action_reasons, inventory_actions
from base.accounts.api import IsAdministrator
from base.accounts.authority import AuthorityContext
from base.accounts.idempotency import idempotent
from base.accounts.permissions import IsAuthenticated


def authority_of(
    request: Request | HttpRequest,
    permission: str | None = None,
    levels: frozenset[str] | None = None,
    *,
    fresh_in_writes: bool = False,
) -> AuthorityContext:
    """`AuthorityContext.for_user` of the person asking, the one place that remembers it: for this
    request and this person only. A read request reads the grants once for all its questions.

    A write keeps the answer of each question, but reads afresh for a new one, so it sees what it
    has changed; `fresh_in_writes` is for a question about the rows as they are after the change.
    """
    http: HttpRequest = getattr(request, "_request", request)  # a probe's copy shares it
    reading = getattr(http, "method", None) in SAFE_METHODS  # no method: ask as for a write
    if fresh_in_writes and not reading:
        return AuthorityContext.for_user(request.user, permission, levels)
    found: dict[Any, AuthorityContext] = http.__dict__.setdefault("_authority", {})
    key = (request.user.pk, permission, levels)
    if key not in found:
        readings = http.__dict__.setdefault("_readings", {}) if reading else None
        found[key] = AuthorityContext.for_user(request.user, permission, levels, readings=readings)
    return found[key]


def forget_authority(request: Request | HttpRequest) -> None:
    """After a write that changes what the person may see: the next question reads afresh."""
    getattr(request, "_request", request).__dict__.pop("_authority", None)


class AdministratorWritesOnly(IsAdministrator):
    def allows(self, request: Request, view: APIView) -> bool:
        # Detail writes are decided in has_object_permission, after the scoped lookup (404 first).
        # shortcut: a custom detail action that never calls get_object() skips that check; give
        # such an action its own permission_classes.
        if request.method in SAFE_METHODS or getattr(view, "detail", False):
            return True
        return super().allows(request, view)

    def has_object_permission(self, request: Request, view: APIView, obj: object) -> bool:
        if request.method in SAFE_METHODS:
            return True
        check = (
            inventory_actions.check_delete
            if request.method == "DELETE"
            else inventory_actions.check_edit
        )
        reason = check(authority_of(request), obj)
        if reason == action_reasons.ADMINISTRATOR:
            self.audit_denial(request, view)
            return False
        if reason:
            raise Conflict(reason)
        return True


class Conflict(APIException):
    status_code = 409
    default_detail = "The object is still referenced and cannot be deleted."
    default_code = "conflict"


class ScopedViewSet(GenericViewSet[Any]):
    permission_classes = [IsAuthenticated, AdministratorWritesOnly]
    # query parameter -> ORM lookup, applied after scoping (never instead of it)
    filter_params: ClassVar[dict[str, str]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "get_queryset" in cls.__dict__ or "queryset" in cls.__dict__:
            raise ImproperlyConfigured(f"{cls.__name__} must implement scoped_queryset(ctx).")

    @property
    def authority(self) -> AuthorityContext:
        return authority_of(self.request)

    def scoped_queryset(self, ctx: AuthorityContext) -> QuerySet[Any]:
        raise ImproperlyConfigured(f"{type(self).__name__} must implement scoped_queryset(ctx).")

    def get_queryset(self) -> QuerySet[Any]:
        return self.scoped_queryset(self.authority)


class ScopedModelViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    mixins.ListModelMixin,
    ScopedViewSet,
):
    @idempotent()
    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        return super().create(request, *args, **kwargs)

    def perform_destroy(self, instance: Any) -> None:
        try:
            instance.delete()
        except ProtectedError:
            raise Conflict from None
