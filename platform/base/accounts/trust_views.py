"""The trusted browser (decision 0138): allauth's trust cookie and fingerprint, without its
"Trust this browser?" page (the choice is made on the code step), plus the person's list."""

from typing import Any

from allauth.account.internal.decorators import login_stage_required
from allauth.mfa.base.views import index as allauth_two_step_index
from allauth.mfa.internal.flows import trust
from allauth.mfa.stages import TrustStage
from allauth.mfa.totp.views import ActivateTOTPView, DeactivateTOTPView
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts import services, trusted_browsers
from base.accounts.models import User
from base.audit import services as audit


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

    @transaction.atomic  # the app is never added while another session stays
    def form_valid(self, form: Any) -> HttpResponse:
        # A sign-in being accepted holds the same lock (AccountAdapter.login), so its session is
        # either ended here or sees the app.
        person = User.objects.select_for_update(no_key=True).get(pk=self.request.user.pk)
        if services.has_totp(person):  # a second click on Activate, or another browser was first
            return HttpResponseRedirect(reverse("mfa_view_recovery_codes"))
        response: HttpResponse = super().form_valid(form)
        services.end_sessions(person, keep=self.request.session.session_key or "")
        trusted_browsers.clear(person)
        return response


class TurnOffTwoStepView(DeactivateTOTPView):  # type: ignore[misc]
    """allauth's turn-off page, ending on Preferences (a `next` is never followed). A role that
    requires two-step is refused by the adapter's `can_delete_authenticator` (allauth's hook)."""

    success_url = "/preferences"

    @transaction.atomic  # two-step is never off without its audit row
    def form_valid(self, form: Any) -> HttpResponse:
        response: HttpResponse = super().form_valid(form)
        return response


@login_required
def two_step_index(request: HttpRequest) -> HttpResponse:
    """Preferences holds all of this page once two-step is on (owner, 23 Dec). Without it, the
    page answers itself: a person whose role requires two-step is sent from Preferences to set-up,
    so sending them on would lead them away from the page they asked for."""
    if services.has_totp(request.user):  # type: ignore[arg-type]
        return HttpResponseRedirect("/preferences")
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
