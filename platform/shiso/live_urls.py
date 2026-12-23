"""The routes of the async process (`shiso.asgi`, served on its own port behind the same proxy): the
requests an agent holds open. A held request must not occupy a sync web worker,
so these are never in `shiso.urls`; the proxy sends `/agent/v1/logs/` here.
The agent's namespace is the same: only the process that answers differs."""

from django.urls import path

from monitoring import logs_api
from monitoring.logs import live

urlpatterns = [
    path("agent/v1/logs/next", live.next_view, name="agent-logs-next"),
    path(
        "agent/v1/logs/<str:request_id>/reply",
        logs_api.AgentLogsReplyView.as_view(),
        name="agent-logs-reply",
    ),
]
