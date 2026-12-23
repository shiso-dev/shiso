"""Monitoring's routes in the async process (`shiso/live_urls.py`): the agent's log requests."""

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
