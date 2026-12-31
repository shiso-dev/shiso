"""The trusted browser (decision 0138): allauth's trust cookie and fingerprint, without its
"Trust this browser?" page (the choice is made on the code step), plus the person's list."""

from typing import Any
from urllib.parse import urlencode, urlsplit

from allauth.account.adapter import get_adapter
from allauth.account.internal.decorators import login_stage_required
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.utils import get_next_redirect_url
from allauth.mfa.base.views import index as allauth_two_step_index
from allauth.mfa.internal.flows import trust
from allauth.mfa.recovery_codes.views import ViewRecoveryCodesView
from allauth.mfa.stages import TrustStage
from allauth.mfa.totp.views import ActivateTOTPView, DeactivateTOTPView
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.forms import Form
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseRedirect,
)
from django.urls import reverse
from django.utils.encoding import iri_to_uri
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts import services, trusted_browsers
from base.accounts.models import User
from base.audit import services as audit

WANTED_KEY = "two_step_wanted"  # the page to open after set-up
REFUSED_KEY = "two_step_refused"  # a mistyped code and allauth's words about it
CAME_FROM_KEY = "two_step_came_from"  # where the turn-off refusal's button leads


def _own_address(request: HttpRequest, address: str) -> str:
    """`address` if allauth would follow it as a `next` (SHISO's own), else the start page.
    Encoded as a redirect is: the check passes tabs and line breaks, which a browser drops from a
    link, so `/<tab>//host` would leave SHISO."""
    ok = address and get_adapter(request).is_safe_url(address)
    return iri_to_uri(address) if ok else "/"


@login_stage_required(stage=TrustStage.key, redirect_urlname="account_login")  # type: ignore[untyped-decorator]
def trust_after_code(request: HttpRequest) -> HttpResponse:
    """Replaces allauth's trust page: the code was right, so trust the browser if "Trust this
    browser" was ticked on the code step."""
    stage = request._login_stage  # type: ignore[attr-defined]
    chosen = request.session.pop(trusted_browsers.CHOICE_KEY, False)
    response: HttpResponse = stage.exit()
    if chosen:
        trust.trust_browser(request, stage.login.user, response)
        trusted_browsers.trust(request, stage.login.user, response)
        audit.record(stage.login.user, "mfa.browser_trusted", stage.login.user)
    return response


class SetUpTwoStepView(ActivateTOTPView):  # type: ignore[misc]
    """allauth's set-up page. Adding the app ends every other session of the person and their
    trusted browsers: none of those was asked for a code."""

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        """Runs before allauth's password question and its "already on" redirect."""
        if not request.user.is_authenticated:
            return super().dispatch(request, *args, **kwargs)  # type: ignore[no-any-return]
        if request.method == "GET" and (wanted := get_next_redirect_url(request)):
            request.session[WANTED_KEY] = wanted
        if services.has_totp(request.user):
            if request.method == "POST":  # a second click on Activate
                return self._to_codes()
            # Taken once: a `next` naming this page would otherwise lead to itself for ever.
            wanted = request.session.pop(WANTED_KEY, "")
            return HttpResponseRedirect(_own_address(request, wanted))
        # Signing in with the password confirms it for adding the first app. The record keeps
        # its time, so allauth's own limit still counts from the sign-in.
        methods = request.session.get(AUTHENTICATION_METHODS_SESSION_KEY, [])
        if methods and methods[-1]["method"] == "password":
            methods[-1]["reauthenticated"] = True
            request.session[AUTHENTICATION_METHODS_SESSION_KEY] = methods
        return super().dispatch(request, *args, **kwargs)  # type: ignore[no-any-return]

    def _to_codes(self) -> HttpResponseRedirect:
        """The recovery codes; `next` also says that they are the first ones."""
        wanted = _own_address(self.request, self.request.session.get(WANTED_KEY, ""))
        query = urlencode({"next": wanted})
        return HttpResponseRedirect(f"{reverse('mfa_view_recovery_codes')}?{query}")

    def get_form(self, form_class: Any = None) -> Form:
        """After a mistyped code: the same secret (a bound form keeps it) and the same words,
        without checking the code again, which would count a second attempt."""
        refused = None
        if self.request.method == "GET":
            refused = self.request.session.pop(REFUSED_KEY, None)
        if refused is None:
            return super().get_form(form_class)  # type: ignore[no-any-return]
        code, message = refused
        form: Form = (form_class or self.get_form_class())(
            user=self.request.user, data={"code": code}
        )

        def refuse() -> None:
            raise ValidationError(message)

        form.clean_code = refuse  # type: ignore[attr-defined]
        return form

    def form_invalid(self, form: Any) -> HttpResponse:
        """A redirect, so Back never meets an answered POST."""
        words = " ".join(message for errors in form.errors.values() for message in errors)
        self.request.session[REFUSED_KEY] = [self.request.POST.get("code", ""), words]
        return HttpResponseRedirect(self.request.path)

    @transaction.atomic  # the app is never added while another session stays
    def form_valid(self, form: Any) -> HttpResponse:
        # A sign-in being accepted holds the same lock (AccountAdapter.login), so its session is
        # either ended here or sees the app.
        person = User.objects.select_for_update(no_key=True).get(pk=self.request.user.pk)
        if services.has_totp(person):  # a second click on Activate, or another browser was first
            return self._to_codes()
        super().form_valid(form)
        response = self._to_codes()
        services.end_sessions(person, keep=self.request.session.session_key or "")
        trusted_browsers.clear(person)
        return response


class TurnOffTwoStepView(DeactivateTOTPView):  # type: ignore[misc]
    """allauth's turn-off page, ending on Preferences (a `next` is never followed). A role that
    requires two-step is refused by the adapter's `can_delete_authenticator` (allauth's hook)."""

    success_url = "/preferences#tab=security"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        """Notes where the person came from before allauth's password question hides it."""
        # Signed in only: a stranger's GET would otherwise leave a session row.
        if request.method == "GET" and request.user.is_authenticated:
            came_from = request.META.get("HTTP_REFERER", "")
            if not came_from:
                request.session.pop(CAME_FROM_KEY, None)
            elif not urlsplit(came_from).path.startswith("/accounts/"):
                request.session[CAME_FROM_KEY] = came_from
        return super().dispatch(request, *args, **kwargs)  # type: ignore[no-any-return]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """A refusal's button leads where the person came from."""
        came_from = self.request.session.get(CAME_FROM_KEY, "")
        back = _own_address(self.request, came_from)
        return {**super().get_context_data(**kwargs), "came_from": back}

    @transaction.atomic  # two-step is never off without its audit row
    def form_valid(self, form: Any) -> HttpResponse:
        response: HttpResponse = super().form_valid(form)
        return response


class RecoveryCodesView(ViewRecoveryCodesView):  # type: ignore[misc]
    """allauth's recovery codes page. Reached from set-up (with `next`) it offers only Download
    and "Open SHISO"."""

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        wanted = _own_address(self.request, get_next_redirect_url(self.request) or "")
        first = "next" in self.request.GET
        return {**super().get_context_data(**kwargs), "first_codes": first, "open_shiso": wanted}


@login_required
def two_step_index(request: HttpRequest) -> HttpResponse:
    """Preferences holds all of this page once two-step is on (owner, 23 Dec). Without it, the
    page answers itself: a person whose role requires two-step is sent from Preferences to set-up,
    so sending them on would lead them away from the page they asked for."""
    if services.has_totp(request.user):  # type: ignore[arg-type]
        return HttpResponseRedirect("/preferences#tab=security")
    response: HttpResponse = allauth_two_step_index(request)
    return response


class ForgetTrustedBrowsersView(APIView):
    """The Preferences page's Forget all button (owner, 12 November)."""

    @extend_schema(request=None, responses={204: None})
    def post(self, request: Request) -> Response:
        trusted_browsers.forget_all(request.user)  # type: ignore[arg-type]
        response = Response(status=204)
        response.delete_cookie(trust.app_settings.TRUST_COOKIE_NAME)
        response.delete_cookie(trusted_browsers.COOKIE)
        return response


class TrustedBrowserSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    label = serializers.CharField()  # type: ignore[assignment]
    created_at = serializers.DateTimeField()
    last_used_at = serializers.DateTimeField()
    expires_at = serializers.DateTimeField()
    current = serializers.BooleanField()


class TrustedBrowsersSerializer(serializers.Serializer[Any]):
    days = serializers.IntegerField()  # how long a trusted browser skips the code
    browsers = TrustedBrowserSerializer(many=True)
    two_step_on = serializers.BooleanField()
    two_step_required = serializers.BooleanField()  # the person must use it
    two_step_for_everyone = serializers.BooleanField()  # because everyone must, not the role


class TrustedBrowsersView(APIView):
    """The signed-in person's own trusted browsers; never the token or its hash."""

    @extend_schema(responses=TrustedBrowsersSerializer)
    def get(self, request: Request) -> Response:
        rows = trusted_browsers.listing(request._request, request.user)  # type: ignore[arg-type]
        user: User = request.user  # type: ignore[assignment]
        return Response(
            {
                "days": trusted_browsers.lifetime_days(),
                "browsers": rows,
                "two_step_on": services.has_totp(user),
                "two_step_required": services.mfa_required_for(user),
                "two_step_for_everyone": services.mfa_for_everyone(),
            }
        )


class TrustedBrowserView(APIView):
    @extend_schema(request=None, responses={204: None})
    def delete(self, request: Request, pk: int) -> Response:
        row = trusted_browsers.forget_one(request.user, pk)  # type: ignore[arg-type]
        if row is None:
            raise Http404
        response = Response(status=204)
        if trusted_browsers.is_this_browser(request._request, row):
            response.delete_cookie(trusted_browsers.COOKIE)
        return response
