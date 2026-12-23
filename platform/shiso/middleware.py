from django.http import HttpRequest, HttpResponse
from django.utils.deprecation import MiddlewareMixin

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


class ContentSecurityPolicyMiddleware(MiddlewareMixin):
    """Sync and async capable (the mixin), so the async process can keep it without a thread."""

    def process_response(self, request: HttpRequest, response: HttpResponse) -> HttpResponse:
        if "Content-Security-Policy" not in response:  # a route may set a policy of its own
            response["Content-Security-Policy"] = CSP
        return response
