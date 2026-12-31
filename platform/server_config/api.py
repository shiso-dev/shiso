"""The one address that the server's own words leave SHISO by."""

from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.authority import AuthorityContext
from fleet.operations import services
from server_config import setup


class ServerSetupTextSerializer(serializers.Serializer[dict[str, object]]):
    result = serializers.CharField(help_text="The server's word for how the check ended.")
    lines = serializers.ListField(child=serializers.CharField(), help_text="Root's text, whole.")
    sum = serializers.CharField(help_text="SHA-256 of the lines, which an order carries.")
    reason = serializers.CharField(help_text="Why the server refused.")
    others = serializers.IntegerField(
        allow_null=True, help_text="How much else the code would reach; null when not counted."
    )
    message = serializers.CharField(help_text="Why there is nothing to show.")
    outcome = serializers.CharField(help_text="Why a set-up did not do what was asked.")


class ServerSetupTextView(APIView):
    @extend_schema(responses=ServerSetupTextSerializer)
    def get(self, request: Request, pk: str) -> Response:
        ctx = AuthorityContext.for_user(request.user)
        operation = (
            services.visible_operations(ctx)
            .filter(pk=pk, action_type__in=(setup.LOOK, setup.APPLY))
            .first()
        )
        # the text names what else is on the server: the right over the whole server, or nothing
        if operation is None or not setup.manages_servers(ctx):
            raise Http404
        return Response(setup.shown(operation))
