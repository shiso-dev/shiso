"""The endpoints of the Logs tabs and the agent's reply route (its long poll is `logs.live`). Every
browser route goes through `logs.relay`, which checks the scope first; no line is kept here."""

from typing import Any

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from fleet.agents import protocol
from fleet.agents.protocol import ProtocolError
from fleet.controllers.agent_views import AgentView
from monitoring.logs import relay, transport

SUBJECT_PARAMETER = OpenApiParameter(
    "subject", str, description="`environment:<id>`, `resource:<id>` or `host:<id>`"
)
SUBJECT = r"^(environment|resource|host):[0-9]{1,18}\Z"


class LogReadSerializer(serializers.Serializer[Any]):
    """What to read. The bounds are `logs-request.json`'s (`relay`): only the types are here."""

    subject = serializers.RegexField(
        SUBJECT, help_text="`environment:<id>`, `resource:<id>` or `host:<id>`"
    )
    source = serializers.CharField(help_text="A source key from the sources endpoint")  # type: ignore[assignment]


class LogSearchSerializer(LogReadSerializer):
    since = serializers.IntegerField(required=False)
    until = serializers.IntegerField(required=False)
    limit = serializers.IntegerField(required=False)
    text = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False)
    regex = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False)
    severity = serializers.CharField(required=False, allow_blank=True)
    cursor = serializers.CharField(required=False, allow_blank=True)


class LogContextSerializer(LogReadSerializer):
    at = serializers.IntegerField(min_value=0, help_text="The line's time in milliseconds")


class LogsView(APIView):
    """A read is a POST, and only a POST: people paste passwords into a search, and an address is
    kept by the proxy's log and by a stored server error. It is never `idempotent`: the stored
    first answer would hold the log lines."""

    permission_classes = [IsAuthenticated]
    serializer: type[LogReadSerializer] = LogSearchSerializer

    def run(self, request: Request, action: Any) -> Any:
        body = self.serializer(data=request.data)
        body.is_valid(raise_exception=True)
        params = dict(body.validated_data)
        kind, _, pk = params.pop("subject").partition(":")
        key = params.pop("source")
        if "severity" in params:
            params["min_severity"] = params.pop("severity")
        try:
            return action(request.user, kind, int(pk), key, params)
        except transport.LogsUnavailable as exc:
            return Response(
                {"state": "unavailable", "reason": exc.reason, "message": exc.message}, status=503
            )

    @extend_schema(request=LogSearchSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request: Request) -> Any:
        return self.run(request, lambda *read: Response(relay.read(*read)))


class SourcesView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(parameters=[SUBJECT_PARAMETER], responses=OpenApiTypes.OBJECT)
    def get(self, request: Request) -> Response:
        kind, _, pk = request.query_params.get("subject", "").partition(":")
        subject = relay.authorize(request.user, kind, int(pk) if pk.isdecimal() else 0)
        return Response({"sources": [s.shown() for s in relay.sources_of(request.user, subject)]})


class ContextView(LogsView):
    serializer = LogContextSerializer

    @extend_schema(request=LogContextSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request: Request) -> Any:
        return self.run(
            request,
            lambda user, kind, pk, key, params: Response(
                relay.context(user, kind, pk, key, params["at"])
            ),
        )


class ExportView(LogsView):
    @extend_schema(request=LogSearchSerializer, responses=OpenApiTypes.STR)
    def post(self, request: Request) -> Any:
        def export(*read: Any) -> HttpResponse:
            response = HttpResponse(relay.export(*read), content_type="text/plain; charset=utf-8")
            response["Content-Disposition"] = 'attachment; filename="logs.txt"'
            return response

        return self.run(request, export)


@extend_schema(exclude=True)
class AgentLogsReplyView(AgentView):
    """The agent's answer to one request it claimed, once. The body goes on the bus in chunks and
    nowhere else. Its size is the one limit of every agent body (`protocol.MAX_BODY_BYTES`, kept by
    the agent's own reply cap); a reply that fails the schema is told to the person at once."""

    def post(self, request: Request, request_id: str) -> Response:
        agent = self.agent(request)
        self.require_right_host(agent)
        sane = len(request_id) == transport.REQUEST_ID_LENGTH and request_id.isalnum()
        if not sane or not transport.take(agent.pk, request_id):
            raise ProtocolError("bad_request", "The request id or the reply is not acceptable.")
        try:
            document = protocol.parse_json(request.body)
            protocol.require_valid("logs-reply.json", document)
        except ProtocolError:
            transport.refuse_reply(agent.pk, request_id, "The reply was not acceptable.")
            raise
        transport.publish_reply(agent.pk, request_id, request.body)
        return Response(status=204)
