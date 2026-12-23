"""Unhandled 500s (decision 0132): one `handler500` for DRF, plain views and middleware alike.

Every failure gets a random error ID, a log entry with the full traceback under that ID and one
`audit_servererror` row holding only scrubbed text. A signed-in person on `/api/v1/` also gets the
scrubbed traceback so the error dialog can show it; token and anonymous callers get the ID only.
"""

import sys
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views import defaults
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base import shell_parts
from base.accounts import services
from base.accounts.models import User
from base.audit.models import ServerError
from base.audit.server_errors import record

# The agents' own answer, from the core module that serves them; read now, because the handler below
# must never fail. None when no loaded module has agents.
AGENT_ERROR = shell_parts.load().server_error
DETAIL = "The server could not finish this request. Quote the error ID when you ask for help."


class ServerErrorSerializer(serializers.Serializer[Any]):
    """The 500 body, and the lookup response. Only `error_id` and `detail` are always present."""

    error_id = serializers.CharField()
    detail = serializers.CharField()
    traceback = serializers.CharField(required=False)
    occurred_at = serializers.DateTimeField(required=False)
    method = serializers.CharField(required=False)
    path = serializers.CharField(required=False)
    status = serializers.IntegerField(required=False)
    version = serializers.CharField(required=False)


def payload(error: ServerError, *, full: bool) -> dict[str, Any]:
    body: dict[str, Any] = {"error_id": error.error_id, "detail": DETAIL}
    if full:
        body |= {
            "traceback": error.traceback,
            "occurred_at": error.occurred_at.isoformat(),
            "method": error.method,
            "path": error.path,
            "status": error.status,
            "version": error.version,
        }
    return body


def allows(user: User, error: ServerError) -> bool:
    """May `user` look this error up? Side-effect free (the lookup writes nothing)."""
    return services.is_administrator(user) or error.user_id == user.pk


def _authenticated_user(request: HttpRequest) -> User | None:
    try:  # the database may be what failed
        user = request.user
        return user if user.is_authenticated else None
    except Exception:
        return None


def _is_signed_in_person(request: HttpRequest, user: User | None) -> bool:
    """A browser session, not a bearer token or a service account."""
    return (
        user is not None and not user.is_service_account and "Authorization" not in request.headers
    )


def server_error(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
    """handler500. Never raises: a failure while recording is logged and the ID still returned."""
    exc = sys.exception() or RuntimeError("500 without an active exception")
    is_agent = request.path.startswith("/agent/v1/")
    user = None if is_agent else _authenticated_user(request)
    error = record(request, exc, user.pk if user else None)
    if is_agent and AGENT_ERROR is not None:
        return AGENT_ERROR(request, *args, **kwargs)  # byte-identical contract
    if request.path.startswith("/api/v1/") and error is not None:
        return JsonResponse(payload(error, full=_is_signed_in_person(request, user)), status=500)
    return defaults.server_error(request, *args, **kwargs)


class ServerErrorView(APIView):
    @extend_schema(responses=ServerErrorSerializer)
    def get(self, request: Request, error_id: str) -> Response:
        error = ServerError.objects.filter(pk=error_id).first()
        if error is None or not allows(request.user, error):  # type: ignore[arg-type]
            raise NotFound  # the same 404 for unknown and not yours
        return Response(payload(error, full=True))
