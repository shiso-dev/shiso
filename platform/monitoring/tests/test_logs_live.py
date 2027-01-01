"""The agent's log long poll is served by the async process, a request waits for the agent
in a row that holds only its parameters, the routes are in the agent namespace, and the host list
computes log access once for the page."""

import asyncio
import threading
import time
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from django.test import AsyncClient, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import Resolver404, get_resolver, resolve
from django.utils import timezone

from base.tests.agents_helpers import signed_headers
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import make_user as authority_user
from base.tests.invitations_grants_helpers import api_as
from base.tests.mfa_helpers import add_totp
from fleet.tests.agents_helpers import make_agent, make_host

LIVE = "shiso.live_urls"
REQUEST = {"kind": "file", "ref": "/x", "limit": 5}
REPLY = {"reply": {"lines": [{"severity": "info", "text": "hello"}]}}


# --------------------------------------------------------------------------------- 3: routes
def test_the_log_routes_are_in_the_agent_namespace_of_the_live_process():
    assert resolve("/agent/v1/logs/next", urlconf=LIVE).url_name == "agent-logs-next"
    assert resolve("/agent/v1/logs/abc/reply", urlconf=LIVE).url_name == "agent-logs-reply"
    with pytest.raises(Resolver404):
        resolve("/agent-logs/v1/next", urlconf=LIVE)  # no second namespace
    names = {getattr(p, "name", None) for p in get_resolver().url_patterns}
    assert not names & {"agent-logs-next", "agent-logs-reply"}  # the sync process serves neither


# ------------------------------------------------------------ 1: a held poll holds no worker
@pytest.mark.django_db(transaction=True)
def test_held_polls_occupy_no_thread_and_a_published_request_reaches_one():
    from monitoring.logs import transport

    agent, client = make_agent()
    key = client.key
    holders = 40
    seen: dict[str, Any] = {}

    async def poll(client: AsyncClient) -> Any:
        meta = signed_headers(key, str(agent.pk), "GET", "/agent/v1/logs/next")
        headers = {k.removeprefix("HTTP_").replace("_", "-"): v for k, v in meta.items()}
        return await client.get("/agent/v1/logs/next", headers=headers)

    async def main() -> list[Any]:
        client = AsyncClient()
        base = threading.active_count()
        tasks = [asyncio.create_task(poll(client)) for _ in range(holders)]
        await asyncio.sleep(2.0)  # past the signature checks: every poll is now waiting
        seen["extra_threads"] = threading.active_count() - base
        return await asyncio.gather(*tasks)

    with (
        override_settings(ROOT_URLCONF=LIVE, MIDDLEWARE=settings.LIVE_MIDDLEWARE),
        _short_polls(transport, 3.0),
    ):
        replies = asyncio.run(main())
    assert [r.status_code for r in replies] == [204] * holders
    assert seen["extra_threads"] < 10, seen  # a sync worker per held poll would be 40


class _short_polls:
    def __init__(self, transport: Any, seconds: float) -> None:
        self.t, self.seconds = transport, seconds

    def __enter__(self) -> None:
        self.old = self.t.POLL_TIMEOUT
        self.t.POLL_TIMEOUT = self.seconds

    def __exit__(self, *exc: object) -> None:
        self.t.POLL_TIMEOUT = self.old


# ------------------------------------------------------------------- 2: no request is lost
@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=LIVE)
def test_a_request_published_between_polls_is_picked_up_on_the_next_poll():
    from monitoring.logs import transport

    agent, client = make_agent()
    got: list[Any] = []
    asker = threading.Thread(
        target=_then_close(
            lambda: got.append(transport.BusTransport(timeout=8).read(agent.pk, REQUEST))
        )
    )
    asker.start()
    time.sleep(0.6)  # the agent is between polls: nothing is listening for the request
    polled = client.get("/agent/v1/logs/next")
    assert polled.status_code == 200, polled.content
    assert polled.json()["query"] == REQUEST
    rid = polled.json()["id"]
    assert client.post(f"/agent/v1/logs/{rid}/reply", REPLY).status_code == 204
    asker.join(10)
    assert got == [REPLY]
    assert client.get("/agent/v1/logs/next").status_code == 204  # taken once, not twice


@pytest.mark.django_db(transaction=True)
def test_a_request_row_holds_only_parameters_and_lives_20_seconds():
    from monitoring.logs import transport
    from monitoring.models import LogRequest

    assert transport.REQUEST_TTL == 20
    assert {f.name for f in LogRequest._meta.get_fields()} == {
        "id",
        "request_id",
        "agent",
        "requested_by",
        "claimed_at",
        "params",
        "created",
        "expires_at",
    }
    agent, _ = make_agent()
    asker = threading.Thread(
        target=_then_close(
            lambda: _quiet(transport.BusTransport(timeout=1.5).read, agent.pk, REQUEST)
        )
    )
    asker.start()
    time.sleep(0.5)
    row = LogRequest.objects.get(agent=agent)
    assert row.params == REQUEST
    assert timedelta(seconds=15) < row.expires_at - timezone.now() <= timedelta(seconds=20)
    asker.join(5)
    assert not LogRequest.objects.exists()  # the person gave up: the row went with them


def _then_close(work: Any) -> Any:
    def run() -> None:
        try:
            work()
        finally:
            connection.close()  # the thread's own, which nothing else gives back

    return run


def _quiet(fn: Any, *args: Any) -> None:
    try:
        fn(*args)
    except Exception:  # noqa: BLE001  (the read times out by design)
        pass


@pytest.mark.django_db(transaction=True)
def test_an_expired_request_is_never_delivered_and_is_pruned():
    from monitoring.logs import transport
    from monitoring.models import LogRequest

    agent, _ = make_agent()
    old = timezone.now() - timedelta(seconds=1)
    LogRequest.objects.create(request_id="e" * 16, agent=agent, params=REQUEST, expires_at=old)
    assert transport.claim(agent.pk) is None
    _quiet(transport.BusTransport(timeout=0.2).read, agent.pk, REQUEST)  # any new read prunes
    assert not LogRequest.objects.filter(request_id="e" * 16).exists()


# -------------------------------------------------------------------- 4: the host list
@pytest.mark.django_db
def test_the_host_list_computes_log_access_in_a_fixed_number_of_queries():
    admin = authority_user("loghostadmin")
    grant(admin, "administrator")
    add_totp(admin)
    api = api_as(admin)

    def queries(hosts: int) -> int:
        while len(_hosts) < hosts:
            _hosts.append(make_host(enrolled=True))
        with CaptureQueriesContext(connection) as ctx:
            response = api.get("/api/v1/models/agents.host/")
        assert response.status_code == 200
        rows = response.json().get("results", response.json())
        assert len(rows) >= hosts and all(r["can_view_logs"] for r in rows)
        return len(ctx)

    _hosts: list[Any] = []
    api.get("/api/v1/models/agents.host/")  # the first request warms per-process caches
    few, many = queries(2), queries(12)
    assert many <= few, (few, many)  # a query per row would add 10
