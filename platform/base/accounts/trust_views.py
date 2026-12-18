"""The trusted browser (decision 0138): allauth's trust cookie and fingerprint, without its
"Trust this browser?" page (the choice is made on the code step), plus the person's list."""

from typing import Any

from allauth.account.internal.decorators import login_stage_required
from allauth.mfa.internal.flows import trust
from allauth.mfa.stages import TrustStage
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_POST
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts import trusted_browsers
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


@login_required
@require_POST
def forget_trusted_browsers(request: HttpRequest) -> HttpResponse:
    """The Two-step sign-in page's Forget all button."""
    trusted_browsers.forget_all(request.user)  # type: ignore[arg-type]
    response = redirect("mfa_index")
    response.delete_cookie(trust.app_settings.TRUST_COOKIE_NAME)
    response.delete_cookie(trusted_browsers.COOKIE)
    return response


@login_required
@require_POST
def forget_one_trusted_browser(request: HttpRequest, pk: int) -> HttpResponse:
    """The Two-step sign-in page's Forget button on one row."""
    if trusted_browsers.forget_one(request.user, pk) is None:  # type: ignore[arg-type]
        raise Http404
    return redirect("mfa_index")


class ForgetTrustedBrowsersView(APIView):
    """The Security settings page's Forget all button (owner, 12 November)."""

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


class TrustedBrowsersView(APIView):
    """The signed-in person's own trusted browsers; never the token or its hash."""

    @extend_schema(responses=TrustedBrowsersSerializer)
    def get(self, request: Request) -> Response:
        rows = trusted_browsers.listing(request._request, request.user)  # type: ignore[arg-type]
        return Response({"days": trusted_browsers.lifetime_days(), "browsers": rows})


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
