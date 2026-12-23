"""Sign-in and the rest of the accounts routes that are not model data.

An add-on extends sign-in by subclassing `SignIn` and overriding `login` (call
`super().login(request)` for the real page).
"""

from allauth.account.views import login as allauth_login
from django.http import HttpRequest, HttpResponse

from base.accounts import api, own_sessions, role_api, session_api, trust_views
from base.controllers import account_views as views
from base.http import Controller, route


class SignIn(Controller):
    """`accounts/login/` and the step after a correct two-step code. Both sit before allauth's
    own routes in the URL list, so they take its paths."""

    @route("accounts/login/", name="account_login")
    def login(self, request: HttpRequest) -> HttpResponse:
        response: HttpResponse = allauth_login(request)
        return response  # allauth's view: our adapter, form and templates

    trust_after_code = route("accounts/2fa/trust/", view=trust_views.trust_after_code)


class Accounts(Controller):
    forget_trusted = route(
        "accounts/2fa/forget-trusted/",
        name="forget-trusted",
        view=trust_views.forget_trusted_browsers,
    )
    forget_trusted_one = route(
        "accounts/2fa/forget-trusted/<int:pk>",
        name="forget-trusted-one",
        view=trust_views.forget_one_trusted_browser,
    )
    api_trusted_browsers = route(
        "api/v1/session/trusted-browsers",
        name="api-trusted-browsers",
        view=trust_views.TrustedBrowsersView.as_view(),
    )
    api_trusted_browser = route(
        "api/v1/session/trusted-browsers/<int:pk>",
        name="api-trusted-browser",
        view=trust_views.TrustedBrowserView.as_view(),
    )
    api_own_sessions = route(
        "api/v1/session/sessions",
        name="api-own-sessions",
        view=own_sessions.OwnSessionsView.as_view(),
    )
    api_own_session = route(
        "api/v1/session/sessions/<int:pk>",
        name="api-own-session",
        view=own_sessions.OwnSessionView.as_view(),
    )
    api_forget_trusted_browsers = route(
        "api/v1/session/forget-trusted-browsers",
        name="api-forget-trusted-browsers",
        view=trust_views.ForgetTrustedBrowsersView.as_view(),
    )
    setup = route(
        "setup/<str:token>", name="setup", kwargs={"purpose": "setup"}, view=views.activate
    )
    invite = route(
        "invite/<str:token>", name="invite", kwargs={"purpose": "invite"}, view=views.activate
    )
    account_ready = route("account-ready", name="account-ready", view=views.account_ready)
    api_roles = route("api/v1/roles", name="api-roles", view=api.RolesView.as_view())
    api_session_activity = route(
        "api/v1/session/activity",
        name="api-session-activity",
        view=session_api.SessionActivityView.as_view(),
    )
    api_session_limits = route(
        "api/v1/session-limits",
        name="api-session-limits",
        view=session_api.SessionLimitsView.as_view(),
    )
    api_role_capability_levels = route(
        "api/v1/role-capability-levels",
        name="api-role-capability-levels",
        view=role_api.RoleCapabilityLevelsView.as_view(),
    )
