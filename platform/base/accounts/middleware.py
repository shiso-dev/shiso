"""Keep people who must use two-step sign-in inside TOTP enrolment until they have enrolled."""

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils.cache import add_never_cache_headers

from base.accounts import services, session_timeout
from base.accounts.models import User
from base.accounts.trust_views import WANTED_KEY


class RequireMfaEnrolmentMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if self._must_enrol(request):
            if request.path.startswith("/api/"):
                # The web app loads the set-up page on this code.
                return JsonResponse(
                    {"code": "two_step_required", "detail": "MFA enrolment required."}, status=403
                )
            if request.method == "GET" and request.path != "/":
                # "Open SHISO" leads here after set-up (trust_views.SetUpTwoStepView).
                request.session[WANTED_KEY] = request.get_full_path()
            response = HttpResponseRedirect(reverse("mfa_activate_totp"))
            # Or Back after set-up finds this redirect in the browser's cache, and loops.
            add_never_cache_headers(response)
            return response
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


# The pages that ask for the password again, by URL name, and what each is asked for.
_CONFIRM_PURPOSES = {
    "mfa_deactivate_totp": "To turn off two-step sign-in",
    "mfa_activate_totp": "To set up two-step sign-in",
    "mfa_view_recovery_codes": "To see your recovery codes",
    "mfa_generate_recovery_codes": "To create new recovery codes",
}


def two_step_context(request: HttpRequest) -> dict[str, Callable[[], object]]:
    """What the sign-in pages say about two-step; a template asks only when it uses it."""

    def must_set_up() -> bool:
        user = request.user
        return isinstance(user, User) and services.mfa_enrolment_required(user)

    def confirm_purpose() -> str:
        """Only our own sentence, chosen by the exact address: nothing of the address is shown."""
        wanted = request.POST.get("next") or request.GET.get("next")
        said = (s for name, s in _CONFIRM_PURPOSES.items() if wanted == reverse(name))
        return next(said, "")

    return {
        "confirm_purpose": confirm_purpose,
        "two_step_for_everyone": services.mfa_for_everyone,
        "must_set_up_two_step": must_set_up,
    }
