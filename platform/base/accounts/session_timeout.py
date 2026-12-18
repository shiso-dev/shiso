"""Automatic sign-out (decision 0123): the server ends a browser session that has been idle too
long or has lived too long, whatever the browser does. Agent and bearer-token requests carry no
session and are not touched."""

import time
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode

from base.accounts.models import User
from base.audit import services as audit
from base.http import NO_SESSION
from base.tenancy.models import PartnerInstallation

SIGNED_IN_AT = "signed_in_at"
LAST_ACTIVITY = "last_activity"
BACKGROUND_HEADER = "X-SHISO-Background"
IDLE_MINUTES = (5, 120)
MAX_HOURS = (1, 24)


def view_exempt(view: Callable[..., Any]) -> bool:
    """True when this view declares itself outside session checks: `base.http.no_session` on a
    function, or a `no_session = True` attribute on its class (`view_class` for a Django class
    view, `cls` for a DRF one). The module loader uses this too, so there is one rule."""
    cls = getattr(view, "view_class", None) or getattr(view, "cls", None)
    return bool(getattr(view, NO_SESSION, False) or getattr(cls, NO_SESSION, False))


def exempt(request: HttpRequest) -> bool:
    """True when the view serving this request is `view_exempt`: not a person using the web app,
    and a stale cookie must not break it. Both session gates ask here."""
    try:
        return view_exempt(resolve(request.path_info).func)
    except Resolver404:
        return False


def now() -> float:
    return time.time()


def limits_seconds() -> tuple[int, int]:
    """(idle, maximum) in seconds, read on every request so a changed limit applies at once."""
    override: tuple[int, int] | None = getattr(settings, "SHISO_SESSION_LIMITS_SECONDS", None)
    if override:  # tests only: seconds
        return override
    row = PartnerInstallation.objects.values_list("idle_timeout_minutes", "max_session_hours")
    idle, hours = row.first() or (60, 12)
    return idle * 60, hours * 3600


@receiver(user_logged_in)
def _start_clock(sender: Any, request: HttpRequest | None, user: User, **kwargs: Any) -> None:
    if request is not None and hasattr(request, "session"):
        request.session[SIGNED_IN_AT] = request.session[LAST_ACTIVITY] = now()


def session_times(request: HttpRequest) -> tuple[float, float]:
    """(signed in, last activity) of this session; a session that predates the clock starts it."""
    session = request.session
    if SIGNED_IN_AT not in session:
        session[SIGNED_IN_AT] = session[LAST_ACTIVITY] = now()
    return session[SIGNED_IN_AT], session.get(LAST_ACTIVITY, session[SIGNED_IN_AT])


def start_data(request: HttpRequest) -> dict[str, Any]:
    """What the shell needs to warn before the idle limit (decision 0088 start data)."""
    idle, maximum = limits_seconds()
    signed_in, last = session_times(request)
    return {
        "idle_seconds": idle,
        "max_seconds": maximum,
        "signed_in_at": signed_in,
        "last_activity": last,
        "server_now": now(),
    }


class SessionTimeoutMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        # `request.user` here comes only from the session cookie, so token-only requests are
        # already skipped; an Authorization header must not exempt a session (DRF falls back to
        # the cookie when the header is not a SHISO token).
        user = request.user
        if (
            not user.is_authenticated
            or exempt(request)
            or request.path.startswith(settings.STATIC_URL)
        ):
            return self.get_response(request)
        assert isinstance(user, User)
        signed_in, last = session_times(request)
        idle, maximum = limits_seconds()
        moment = now()
        reason = (
            ("session.idle_expired", idle)
            if moment - last >= idle
            else ("session.max_expired", maximum)
            if moment - signed_in >= maximum
            else None
        )
        if reason is None:
            # A background request (polling, prefetch) is checked but never counts as activity.
            if request.headers.get(BACKGROUND_HEADER) != "1":
                request.session[LAST_ACTIVITY] = moment
            return self.get_response(request)
        audit.record(user, reason[0], user, detail={"limit_seconds": reason[1]})
        logout(request)  # flushes the session
        if request.path.startswith("/accounts/") or request.headers.get("Authorization"):
            # Sign-in pages now see an anonymous visitor; a request with its own credentials is
            # judged by them alone (a SHISO token still works, anything else finds no session).
            return self.get_response(request)
        if request.path.startswith("/api/"):
            return JsonResponse(
                {"code": "session_expired", "detail": "Your session has ended. Sign in again."},
                status=401,
            )
        target = request.get_full_path()
        safe = url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
        login = reverse("account_login")
        return HttpResponseRedirect(f"{login}?{urlencode({'next': target})}" if safe else login)
