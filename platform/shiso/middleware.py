import json

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.urls import Resolver404, resolve
from django.utils.deprecation import MiddlewareMixin

from base.http import LARGE_FORM, UNREAD_BODY

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def too_large(path: str) -> tuple[bytes, dict[str, str]]:
    """The body and headers of a 413 for this path: as the agents' contract or the API has its
    errors, and for a page the words alone."""
    words = "The request is too large."
    headers = {"Content-Type": "application/json"}
    if path.startswith("/agent/v1/"):
        data: dict[str, object] = {"error": {"code": "payload_too_large", "message": words}}
        headers["Shiso-Agent-Protocol"] = str(settings.SHISO_AGENT_PROTOCOL_ACCEPTED[1])
    elif path.startswith("/api/"):
        data = {"detail": words}
    else:
        return words.encode(), {"Content-Type": "text/plain; charset=utf-8"}
    return json.dumps(data).encode(), headers


class BodyLimitMiddleware(MiddlewareMixin):
    """Refuses by Content-Length, so it must be first: nothing has read the body yet. A wrong or
    missing number needs no rule, as Django then reads nothing."""

    def process_request(self, request: HttpRequest) -> HttpResponse | None:
        try:
            length = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            return None
        if length <= settings.DATA_UPLOAD_MAX_MEMORY_SIZE:
            return None
        if self._unread(request) or self._large_form(request):
            return None
        body, headers = too_large(request.path_info)
        return HttpResponse(body, status=413, headers=headers)

    @staticmethod
    def _unread(request: HttpRequest) -> bool:
        try:
            view = resolve(request.path_info).func
        except Resolver404:
            return False
        return bool(getattr(view, UNREAD_BODY, False))

    @staticmethod
    def _large_form(request: HttpRequest) -> bool:
        if request.method != "POST" or request.content_type != "multipart/form-data":
            return False
        try:
            view = resolve(request.path_info).func
        except Resolver404:
            return False
        return bool(getattr(getattr(view, "cls", None), LARGE_FORM, False))


class ContentSecurityPolicyMiddleware(MiddlewareMixin):
    """Sync and async capable (the mixin), so the async process can keep it without a thread."""

    def process_response(self, request: HttpRequest, response: HttpResponse) -> HttpResponse:
        if "Content-Security-Policy" not in response:  # a route may set a policy of its own
            response["Content-Security-Policy"] = CSP
        return response
