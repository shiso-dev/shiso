"""The agent endpoints under /agent/v1/ (agent-v1.md section 6).

Every view here authenticates with `AgentSignatureAuthentication` and nothing else, and every
non-2xx answer has the contract's error body, including those DRF produces itself.
"""

import logging
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.views import defaults
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound
from rest_framework.exceptions import PermissionDenied as DRFPermissionDenied
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.permissions import AllowAny
from base.audit import server_errors
from fleet.agents import job_secrets, protocol, services, tasks, tools
from fleet.agents.authentication import AgentPrincipal, AgentSignatureAuthentication
from fleet.agents.models import Agent
from fleet.agents.protocol import ProtocolError

logger = logging.getLogger(__name__)

# Status -> code for errors that DRF itself raises (405, 401 from permissions, ...).
FALLBACK_CODES = {401: "missing_signature", 403: "bad_request", 404: "bad_request"}


def agent_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    if isinstance(exc, Http404):  # what DRF's own handler does with the two Django ones
        exc = NotFound()
    elif isinstance(exc, PermissionDenied):
        exc = DRFPermissionDenied()
    if not isinstance(exc, APIException):
        # A bug of ours. DRF would re-raise it and Django answer with an HTML page (a stack trace
        # when DEBUG is on); the contract wants its JSON error, and the traceback goes to the log.
        logger.error("Unhandled exception on an agent endpoint", exc_info=exc)
        server_errors.record(context["request"], exc)  # the response below is unchanged
        return Response(protocol.internal_error_body(), status.HTTP_500_INTERNAL_SERVER_ERROR)
    if isinstance(exc, ProtocolError):
        code, message, extra = exc.code, exc.message, exc.extra
    else:
        code = FALLBACK_CODES.get(exc.status_code, "bad_request")
        message, extra = "The request was refused.", {}
    response = Response({"error": {"code": code, "message": message, **extra}}, exc.status_code)
    if exc.status_code == 401:
        response["WWW-Authenticate"] = 'Signature realm="shiso-agent"'
    if exc.status_code == 426:
        low, high = protocol.accepted_protocol()
        response["Shiso-Agent-Protocol-Supported"] = f"{low}-{high}"
    return response


class IsAgent(BasePermission):
    def allows(self, request: Request, view: APIView) -> bool:
        return isinstance(request.user, AgentPrincipal)

    def has_permission(self, request: Request, view: APIView) -> bool:
        return self.allows(request, view)


class AgentView(APIView):
    no_session = True  # signed agent requests carry no session (fleet.agents.authentication)
    authentication_classes = [AgentSignatureAuthentication]
    permission_classes = [IsAgent]
    parser_classes: list[Any] = []  # bodies are parsed strictly here (protocol.parse_json)

    def get_exception_handler(self) -> Any:
        return agent_exception_handler

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        super().initial(request, *args, **kwargs)  # authentication, then permissions
        # After authentication, so a caller without a valid signature learns nothing here.
        if request.META.get("QUERY_STRING"):
            raise ProtocolError("bad_request", "v1 endpoints take no query parameters.")
        if request.body and not request.content_type.startswith("application/json"):
            raise ProtocolError("bad_request", "Content-Type must be application/json.")

    def finalize_response(self, request: Request, response: Response, *a: Any, **kw: Any) -> Any:
        response = super().finalize_response(request, response, *a, **kw)
        response["Shiso-Agent-Protocol"] = str(protocol.accepted_protocol()[1])
        return response

    @staticmethod
    def agent(request: Request) -> Agent:
        agent: Agent | None = request.user.agent  # type: ignore[union-attr]
        assert agent is not None  # only POST /enroll authenticates without one
        return agent

    @staticmethod
    def require_right_host(agent: Agent) -> None:
        if agent.wrong_host:
            raise ProtocolError("wrong_host", "The machine id differs from the enrolled one.", 403)

    @staticmethod
    def body(request: Request, schema: str) -> dict[str, Any]:
        document = protocol.parse_json(request.body, nul=False)
        protocol.require_valid(schema, document)
        return dict(document)

    def reply(self, agent: Agent, **extra: Any) -> Response:
        return Response(
            {
                "agent_id": str(agent.pk),
                "server_time_ms": protocol.server_time_ms(),
                "protocol": dict(zip(("min", "max"), protocol.accepted_protocol(), strict=True)),
                **extra,
            }
        )


class EnrollView(AgentView):
    def post(self, request: Request) -> Response:
        agent = services.enroll(self.body(request, "enroll-request.json"))
        return self.reply(agent)


class HeartbeatView(AgentView):
    def post(self, request: Request) -> Response:
        agent = self.agent(request)
        if not services.record_heartbeat(agent, self.body(request, "heartbeat.json")):
            raise ProtocolError("wrong_host", "The machine id differs from the enrolled one.", 403)
        return self.reply(
            agent,
            takes_server=True,  # an older platform refuses the field, so the agent waits for this
            probes=agent.probe_list(),
            interval_s=agent.sample_interval(),
        )


class TasksNextView(AgentView):
    def get(self, request: Request) -> Response:
        agent = self.agent(request)
        self.require_right_host(agent)
        principal: AgentPrincipal = request.user  # type: ignore[assignment]
        # A stale agent gets nothing from what was queued while it was away: its first request
        # after a gap refreshes last_seen and is answered 204 (section 6.2).
        if not services.is_live(principal.previous_last_seen):
            return Response(status=status.HTTP_204_NO_CONTENT)
        task = tasks.offer_next(agent)
        if task is None:
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(tasks.envelope(task))


class ResultView(AgentView):
    def post(self, request: Request, task_id: str) -> Response:
        agent = self.agent(request)
        self.require_right_host(agent)
        outcome, fence = tasks.record_result(agent, task_id, self.body(request, "task-result.json"))
        return Response({"status": outcome, "fence": fence})


class JobSecretsView(AgentView):
    """No `require_right_host` here: a wrong host is one of the refusals that all read the same."""

    def post(self, request: Request, task_id: str) -> Response:
        if request.body:
            raise ProtocolError("bad_request", "This endpoint takes no body.")
        values = job_secrets.give(self.agent(request), task_id)
        return Response(
            {"task_id": task_id, "values": values}, headers={"Cache-Control": "no-store"}
        )


class RotateView(AgentView):
    def post(self, request: Request) -> Response:
        agent = self.agent(request)
        self.require_right_host(agent)
        signed_by = request.user.public_key  # type: ignore[union-attr]
        services.rotate_key(agent, signed_by, self.body(request, "rotate-request.json"))
        return Response({"agent_id": str(agent.pk), "server_time_ms": protocol.server_time_ms()})


class FallbackView(AgentView):
    """Any other path or method under /agent/v1/ gets the contract's error body, not Django's."""

    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        raise ProtocolError("bad_request", "No such endpoint.", 404)

    post = put = patch = delete = get


class PublicFileView(AgentView):
    """Unauthenticated GET of a file that is public by design: the installer and the agent
    build with its manifest. None of them holds a secret; the installer checks the SHA-256."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]


class InstallScriptView(PublicFileView):
    def get(self, request: Request) -> HttpResponse:
        script = (Path(__file__).parent.parent / "agents" / "scripts" / "install.sh").read_bytes()
        return HttpResponse(script, content_type="text/x-shellscript; charset=utf-8")


# The only files /agent/v1/dist/ serves, and their media types.
DIST_FILES = {
    "manifest.json": "application/json",
    "manifest.json.sig": "text/plain",
    "shiso-agent-linux-amd64": "application/octet-stream",
    "shiso-agent-helper-linux-amd64": "application/octet-stream",
    "shiso-agent-linux-arm64": "application/octet-stream",
    "shiso-agent-helper-linux-arm64": "application/octet-stream",
    **dict.fromkeys(tools.files(), "application/octet-stream"),
}


class DistFileView(PublicFileView):
    def get(self, request: Request, name: str) -> FileResponse:
        path: Path | None = Path(settings.SHISO_AGENT_DIST_DIR) / name
        if name in tools.files() and (path := tools.kept(name)) is None:
            tools.wanted()  # a server waits for it
        if name not in DIST_FILES or path is None or not path.is_file():
            raise ProtocolError("bad_request", "No such file. Has the agent been built?", 404)
        return FileResponse(path.open("rb"), content_type=DIST_FILES[name])


def server_error(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
    """handler500: failures that DRF never sees (middleware, URL resolution) on /agent/v1/ also
    get the contract's JSON error; every other path keeps Django's page."""
    if request.path.startswith("/agent/v1/"):
        response = JsonResponse(protocol.internal_error_body(), status=500)
        response["Shiso-Agent-Protocol"] = str(protocol.accepted_protocol()[1])
        return response
    return defaults.server_error(request, *args, **kwargs)
