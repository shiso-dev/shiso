"""Keep users who hold an MFA-required grant inside TOTP enrolment until they have enrolled."""

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import reverse

from base.accounts import services, session_timeout
from base.accounts.models import User


class RequireMfaEnrolmentMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if self._must_enrol(request):
            if request.path.startswith("/api/"):
                return JsonResponse({"detail": "MFA enrolment required."}, status=403)
            return HttpResponseRedirect(reverse("mfa_activate_totp"))
        return self.get_response(request)

    @staticmethod
    def _must_enrol(request: HttpRequest) -> bool:
        if not request.user.is_authenticated:
            return False
        allowed = (
            reverse("mfa_index"),  # allauth's MFA pages (activation, recovery codes, ...)
            reverse("account_logout"),
            reverse("account_reauthenticate"),  # TOTP activation asks for the password again
            settings.STATIC_URL,
        )
        if request.path.startswith(allowed) or session_timeout.exempt(request):
            return False
        assert isinstance(request.user, User)
        return services.mfa_enrolment_required(request.user)
