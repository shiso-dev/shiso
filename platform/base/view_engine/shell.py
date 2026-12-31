from dataclasses import asdict
from typing import Any

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.template import TemplateDoesNotExist
from django.template.loader import get_template
from django.utils import timezone
from django.views.decorators.http import require_safe
from rest_framework.request import Request

from base.accounts import session_timeout
from base.accounts.authority import AuthorityContext
from base.accounts.models import InterfacePreference, User
from base.accounts.scoping import authority_of
from base.accounts.services import active_grants
from base.configuration.values import settings_value
from base.view_engine.menu import declared_groups, navigation_for

THEME_COOKIE = "shiso_theme"
THEME_COOKIE_AGE = 365 * 24 * 60 * 60


def _api_request(request: HttpRequest) -> Request:
    user = request.user
    assert isinstance(user, User)
    api_request = Request(request)
    api_request.user = user
    api_request.authority = AuthorityContext.for_user(user)  # type: ignore[attr-defined]
    return api_request


def _render_shell(
    request: HttpRequest, api_request: Request, navigation: dict[str, Any], status: int = 200
) -> HttpResponse:
    try:
        template = get_template("index.html")
    except TemplateDoesNotExist:
        return HttpResponse(
            "The web app is not built: run npm run build in web/",
            content_type="text/plain",
            # A page that is not there stays so, built or not.
            status=503 if status == 200 else status,
            headers={"Cache-Control": "no-cache"},
        )
    user = request.user
    assert isinstance(user, User)
    preference = InterfacePreference.objects.filter(user=user).first()
    theme = preference.theme if preference else "system"
    authority = {
        key: sorted(value) if isinstance(value, frozenset) else value
        for key, value in asdict(authority_of(api_request)).items()
    }
    start_data = {
        "user": {
            "id": user.pk,
            "username": user.username,
            "display_name": user.get_full_name() or user.username,
            "role_name": ", ".join(
                active_grants(user)
                .order_by("role__name")
                .values_list("role__name", flat=True)
                .distinct()
            )
            or "No active role",
        },
        "authority": authority,
        "navigation": navigation,
        "server_time": timezone.now().isoformat(),
        "csrf_token": get_token(request),
        "session": session_timeout.start_data(request),
        "page_size": settings_value("base.list_page_size"),
        "export_row_limit": settings_value("base.export_row_limit"),
        "theme": theme,
        "live": settings.SHISO_LIVE,
    }
    response = HttpResponse(
        template.render({"start_data": start_data, "theme": theme}, request),
        status=status,
        # Not stored: Back after signing out must not bring the page back from memory.
        headers={"Cache-Control": "no-store"},
    )
    # The sign-in pages are drawn before anyone is known, so the choice also lives in a cookie
    # (no personal data). The script cannot be HttpOnly: theme.ts rewrites it on a change.
    response.set_cookie(
        THEME_COOKIE,
        theme,
        max_age=THEME_COOKIE_AGE,
        samesite="Lax",
        secure=request.is_secure(),
        httponly=False,
    )
    return response


@require_safe
@login_required
def shell(request: HttpRequest) -> HttpResponse:
    if any(
        item.route == request.path
        for group in declared_groups()
        if group.key == "base.menu_settings"
        for item in group.items
    ):
        return settings_shell(request)
    api_request = _api_request(request)
    return _render_shell(request, api_request, navigation_for(api_request))


@require_safe
@login_required
def design_components(request: HttpRequest) -> HttpResponse:
    """The design components page: administrators only, and in no menu (decision 0130)."""
    api_request = _api_request(request)
    # Not found is the app's own page, sent as 404.
    status = 200 if api_request.authority.is_administrator else 404  # type: ignore[attr-defined]
    return _render_shell(request, api_request, navigation_for(api_request), status)


@require_safe
@login_required
def settings_shell(request: HttpRequest) -> HttpResponse:
    api_request = _api_request(request)
    navigation = navigation_for(api_request)
    tabs = [
        item
        for group in navigation["apps"]
        if group["key"] == "base.menu_settings"
        for item in group["items"]
    ]
    if tabs and request.path == "/settings":
        return redirect(tabs[0]["route"])
    status = 200 if request.path in {tab["route"] for tab in tabs} else 404
    return _render_shell(request, api_request, navigation, status)
