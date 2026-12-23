"""The agent's log long poll, served by the async process: a
held poll is a waiting coroutine, not a sync worker. The request itself is read from its row;
the wake-up on the bus only ends the wait early.

A held poll holds no database connection: each sync step closes it when it is done, so the
pool is for the steps, not for the waiting. One poll is held per agent: a newer poll ends the
older one."""

import time
from typing import Any, cast

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest, HttpResponse, JsonResponse
from drf_spectacular.utils import extend_schema
from rest_framework.request import Request
from rest_framework.response import Response

from base import bus
from fleet.controllers.agent_views import AgentView
from monitoring.logs import transport

# shortcut: the polls held by this process only; a second async process would not see them.
_current: dict[str, object] = {}


@extend_schema(exclude=True)
class _Who(AgentView):
    """Checks the signature and the host, and says which agent this is."""

    def get(self, request: Request) -> Response:
        agent = self.agent(request)
        self.require_right_host(agent)
        return Response({"agent": str(agent.pk)})


def _authenticate(request: HttpRequest) -> Any:
    try:
        return _Who.as_view()(request)
    finally:
        connection.close()  # back to the pool before the wait


def _claim(agent_key: str) -> dict[str, object] | None:
    try:
        transport.prune()
        return transport.claim(agent_key)
    finally:
        connection.close()


async def next_request(agent_key: str) -> dict[str, object] | None:
    """The next request for this agent, or None after `transport.POLL_TIMEOUT` seconds (or when a
    newer poll of the same agent took over)."""
    deadline = time.monotonic() + transport.POLL_TIMEOUT
    payload = agent_key.replace("-", "")
    mine = _current[agent_key] = object()
    hub = bus.hub([transport.WAKE_CHANNEL])
    hub.wake(transport.WAKE_CHANNEL, payload)  # the older poll looks and finds it is not current
    try:
        async with hub.watch(transport.WAKE_CHANNEL, payload) as wait:
            while _current.get(agent_key) is mine:
                if found := await sync_to_async(_claim)(agent_key):
                    return found
                if not await wait(deadline - time.monotonic()):
                    return None
            return None
    finally:
        if _current.get(agent_key) is mine:
            del _current[agent_key]


async def next_view(request: HttpRequest) -> HttpResponse:
    who = await sync_to_async(_authenticate)(request)
    if who.status_code != 200:
        return cast(HttpResponse, who)
    found = await next_request(who.data["agent"])
    return JsonResponse(found) if found else HttpResponse(status=204)
