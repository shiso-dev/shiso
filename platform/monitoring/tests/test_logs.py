# ruff: noqa: E501
"""Log reading through the relay: nothing is stored anywhere, scope holds on every route, and the real transport (the PostgreSQL bus)
carries a reply between two workers."""

import base64
import json
import threading
import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from base.audit.models import AuditEvent
from base.bus import NOTIFY_LIMIT, publish, subscribe
from base.tests.agents_helpers import AgentClient  # noqa: F401
from base.tests.authority_helpers import grant  # noqa: F401
from base.tests.authority_helpers import make_user as authority_user
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as
from base.tests.mfa_helpers import add_totp
from discovery.models import Relation, Resource, Scan
from fleet.tests.agents_helpers import make_agent, make_operation
from monitoring.logs import chunks, transport
from monitoring.logs.chunks import Assembler, Incomplete
from monitoring.models import LogRequest

pytestmark = pytest.mark.django_db
MARKER = "ZZLOGMARKER9f3a"


# ---------------------------------------------------------------------------------- chunking
def test_chunks_are_under_the_notify_limit_and_reassemble_in_any_order():
    data = bytes(range(256)) * 200  # 51 KB
    parts = chunks.split(data)
    assert len(parts) > 5 and all(len(p.encode()) < NOTIFY_LIMIT for p in parts)
    a = Assembler()
    for p in reversed(parts + parts[:2]):  # out of order, two duplicates
        a.add(p)
    assert a.complete and a.join() == data
    empty = Assembler()
    for p in chunks.split(b""):
        empty.add(p)
    assert empty.join() == b""


def test_a_missing_or_damaged_chunk_fails_closed():
    parts = chunks.split(b"x" * 20000)
    a = Assembler()
    for p in parts[:-1]:
        a.add(p)
    assert not a.complete
    with pytest.raises(Incomplete) as e:
        a.join()
    assert e.value.reason == "missing_chunk"
    for bad in [
        "not json",
        json.dumps({"i": 0}),
        json.dumps({"i": 5, "n": 2, "d": ""}),
        json.dumps({"i": 0, "n": 99999, "d": ""}),
        json.dumps({"i": 0, "n": 2, "d": "!!"}),
    ]:
        with pytest.raises(Incomplete):
            Assembler().add(bad)
    other = Assembler()
    other.add(parts[0])
    with pytest.raises(Incomplete):  # the same chunk twice with other content
        other.add(json.dumps({"i": 0, "n": len(parts), "d": base64.b64encode(b"other").decode()}))
    with pytest.raises(Incomplete):  # another total
        other.add(json.dumps({"i": 1, "n": len(parts) + 1, "d": ""}))


# ------------------------------------------------------------------------------------- the bus
def test_the_bus_delivers_to_a_listener_and_writes_no_table():
    before = {t: _count(t) for t in connection.introspection.table_names()}
    with subscribe(["t.one"]) as sub:
        publish("t.one", "hello")
        publish("t.two", "not for me")
        got = list(sub.messages(0.5))
    assert got == [("t.one", "hello")]
    assert before == {t: _count(t) for t in before}
    with pytest.raises(ValueError):
        publish("t.one", "x" * NOTIFY_LIMIT)


def _count(table: str) -> int:
    with connection.cursor() as c:
        c.execute(f'SELECT count(*) FROM "{table}"')
        return int(c.fetchone()[0])


# ------------------------------------------------------------------- the real transport
def next_request(agent_id: Any, timeout: float = 5) -> dict[str, Any]:
    """What the agent's poll does, without the HTTP: take the request when it is there."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if found := transport.claim(agent_id):
            return found
        time.sleep(0.05)
    raise AssertionError("no request arrived")


def agent_answers(
    agent_id: Any, reply: dict[str, Any], *, drop_last: bool = False
) -> threading.Thread:
    """A second worker plays the agent: it takes the request, then publishes the reply chunks."""

    def run() -> None:
        try:
            found = next_request(agent_id)
            parts = chunks.split(json.dumps(reply).encode())
            for part in parts[:-1] if drop_last else parts:
                publish(transport.reply_channel(agent_id, found["id"]), part)
        finally:
            connection.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


@pytest.mark.django_db(transaction=True)
def test_the_reply_arrives_at_another_worker_than_the_one_that_got_the_request():
    big = {
        "reply": {
            "lines": [
                {"severity": "info", "text": f"{MARKER} {i} " + "x" * 300} for i in range(200)
            ]
        }
    }
    agent, _ = make_agent()
    t = agent_answers(agent.pk, big)
    got = transport.BusTransport(timeout=5).read(
        agent.pk, {"kind": "file", "ref": "/x", "limit": 5}
    )
    t.join(10)
    assert got == big


@pytest.mark.django_db(transaction=True)
def test_no_reply_and_a_missing_chunk_fail_closed_with_a_clear_message():
    agent, _ = make_agent()
    with pytest.raises(transport.LogsUnavailable) as e:
        transport.BusTransport(timeout=0.3).read(
            agent.pk, {"kind": "file", "ref": "/x", "limit": 1}
        )
    assert e.value.reason == "no_reply" and "did not answer" in e.value.message
    other, _ = make_agent()
    t = agent_answers(
        other.pk, {"reply": {"lines": [{"severity": "info", "text": "x" * 20000}]}}, drop_last=True
    )
    with pytest.raises(transport.LogsUnavailable) as e:
        transport.BusTransport(timeout=1.5).read(
            other.pk, {"kind": "file", "ref": "/x", "limit": 1}
        )
    t.join()
    assert e.value.reason == "missing_chunk"


# ----------------------------------------------------------------------------- scope fixtures
class Fake:
    """A transport that answers from memory: lines carry the marker."""

    def __init__(self) -> None:
        self.asked: list[tuple[UUID | str, dict[str, Any]]] = []

    def read(
        self, agent_id: UUID | str, request: dict[str, Any], by: int | None = None
    ) -> dict[str, Any]:
        self.asked.append((agent_id, request))
        return {
            "reply": {
                "lines": [{"at": 1766397600000, "severity": "error", "text": f"{MARKER} boom"}],
                "cursor": "c1",
                "at_start": True,
                "oldest": 1766397000,
            }
        }


@pytest.fixture
def fake():
    f = Fake()
    old = transport.use(f)
    yield f
    transport.use(old)


def serve(env: Any, unit: str = "odoo-17.service") -> Any:
    agent, _ = make_agent()
    scan = Scan.objects.create(operation=make_operation(), host=agent.host)
    now = timezone.now()

    def res(kind: str, identity: str, **kw: Any) -> Any:
        return Resource.objects.create(
            kind=kind,
            identity=identity,
            name=identity,
            host=agent.host,
            state="adopted",
            first_seen=now,
            last_seen=now,
            first_scan=scan,
            last_scan=scan,
            **kw,
        )

    runtime = res("runtime", f"rt-{env.pk}", attributes={"unit": unit}, flavor="systemd")
    database = res("database", f"db-{env.pk}", environment=env)
    server = res("postgres_server", f"pg@h{agent.host_id}:5432")
    for kind, target, basis in (("serves", database, "t"), ("uses_server", server, "local")):
        Relation.objects.create(
            kind=kind, source=runtime, target=target, basis=basis, last_scan=scan
        )
    res("route", f"route-{env.pk}", flavor="nginx")
    return agent


@pytest.fixture
def people(world):  # noqa: F811
    admin = authority_user("logadmin")
    grant(admin, "administrator")
    add_totp(admin)  # administrator authority needs MFA
    dev_a, dev_b, consultant = authority_user("deva"), authority_user("devb"), authority_user("fca")
    grant(dev_a, "developer", client=world.a)
    grant(dev_b, "developer", client=world.b)
    grant(consultant, "functional_consultant", client=world.a)
    return {"admin": admin, "a": dev_a, "b": dev_b, "fc": consultant}


PATHS = {"/logs/": "", "context": "context/", "export": "export/"}


def log_read(
    kind: str, env: Any, source: str = "odoo:odoo-17.service", **q: Any
) -> tuple[str, dict[str, Any]]:
    """The address and the body of one read, for `client.post(*log_read(...), format="json")`."""
    body = {"subject": f"environment:{env.pk}", "source": source, **q}
    return f"/api/v1/monitoring/logs/{PATHS[kind]}", body


# ---------------------------------------------------------------------------- (d) scope
def test_scope_holds_on_every_route(world, people, fake):
    stg, prod, other = world.envs["A1-stg"], world.envs["A1-prod"], world.envs["B1-stg"]
    for env in (stg, prod, other):
        serve(env)
    routes = [
        log_read("/logs/", stg),
        log_read("/logs/", stg, cursor="c0"),
        log_read("context", stg, at=1766397600000),
        log_read("export", stg),
    ]
    for route in routes:  # a person of client A reads client A's non-production logs
        assert api_as(people["a"]).post(*route, format="json").status_code == 200, route
    n = len(fake.asked)
    for who in ("b", "fc"):  # client B, and a person whose level is only sanitized
        for route in routes:
            assert api_as(people[who]).post(*route, format="json").status_code == 404, (who, route)
    for route in [
        log_read("/logs/", prod),
        log_read("/logs/", prod, cursor="c0"),
        log_read("context", prod, at=1),
        log_read("export", prod),
    ]:
        assert api_as(people["a"]).post(*route, format="json").status_code == 404, (
            route
        )  # production needs the higher level
        assert api_as(people["admin"]).post(*route, format="json").status_code == 200, route
    for route in [log_read("/logs/", other), log_read("export", other)]:
        assert api_as(people["a"]).post(*route, format="json").status_code == 404
    assert len(fake.asked) == n + 4  # the refused asked nobody; the admin's four reads did
    assert (
        api_as(people["a"])
        .post(*log_read("/logs/", stg, subject=f"host:{stg.pk}"), format="json")
        .status_code
        == 404
    )  # hosts: administrators
    assert make_anon().post(*log_read("/logs/", stg), format="json").status_code in (401, 403)


def make_anon() -> Any:
    from rest_framework.test import APIClient

    return APIClient()


def test_the_tab_follows_the_route(world, people):
    stg = world.envs["A1-stg"]
    serve(stg)
    for who, shown in (("a", True), ("b", False), ("fc", False), ("admin", True)):
        r = api_as(people[who]).get(f"/api/v1/models/tenancy.environment/{stg.pk}")
        if r.status_code == 200:
            assert r.json()["can_view_logs"] is shown, who
        else:
            assert not shown, who


def test_limits_come_from_the_schema_and_a_bad_request_asks_nobody(world, people, fake):
    stg = world.envs["A1-stg"]
    serve(stg)
    for q in ({"limit": 2001}, {"limit": 0}, {"regex": "a" * 257}, {"severity": "loud"}):
        assert (
            api_as(people["a"]).post(*log_read("/logs/", stg, **q), format="json").status_code
            == 400
        ), q
    assert not fake.asked
    assert (
        api_as(people["a"]).post(*log_read("/logs/", stg, source="nope"), format="json").status_code
        == 404
    )


class RefusingRegex:
    """An agent that refuses the expression, with words of its own."""

    def __init__(self, code: str) -> None:
        self.code = code

    def read(
        self, agent_id: UUID | str, request: dict[str, Any], by: int | None = None
    ) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": "error parsing regexp: AGENTWORDS"}}


@pytest.mark.parametrize("kind", ["/logs/", "export"])
def test_a_refused_search_is_answered_on_its_field_in_plain_words(world, people, kind):
    """The same shape and words whether the agent or the platform refuses."""
    stg = world.envs["A1-stg"]
    serve(stg)

    def refused(code: str, **q: Any) -> Any:
        old = transport.use(RefusingRegex(code))
        try:
            r = api_as(people["a"]).post(*log_read(kind, stg, **q), format="json")
        finally:
            transport.use(old)
        assert r.status_code == 400, r.content
        return r.json()

    invalid = refused("regex_invalid", regex="(unclosed")
    assert list(invalid) == ["regex"] and "not valid" in invalid["regex"][0]
    by_agent = refused("regex_too_long", regex="(a{9}){9}")
    assert list(by_agent) == ["regex"] and "too long or too complex" in by_agent["regex"][0]
    assert refused("unused", regex="a" * 257) == by_agent  # the platform refuses it, unasked
    text = refused("unused", text="a" * 257)
    assert list(text) == ["text"] and "too long" in text["text"][0]
    for body in (invalid, by_agent, text):
        assert "AGENTWORDS" not in str(body) and "maxLength" not in str(body)


@pytest.mark.parametrize("kind", ["/logs/", "export"])
def test_a_refused_time_range_is_answered_on_its_field(world, people, kind):
    stg = world.envs["A1-stg"]
    serve(stg)
    old = transport.use(RefusingRegex("range_too_large"))
    try:
        r = api_as(people["a"]).post(*log_read(kind, stg, since=1), format="json")
    finally:
        transport.use(old)
    assert r.status_code == 400 and list(r.json()) == ["since"], r.content
    assert "24 hours" in r.json()["since"][0] and "AGENTWORDS" not in r.content.decode()


def test_a_helper_refusal_is_setup_needed_with_the_exact_thing_to_enable(world, people):
    stg = world.envs["A1-stg"]
    serve(stg)

    class Refusing:
        def read(
            self, agent_id: UUID | str, request: dict[str, Any], by: int | None = None
        ) -> dict[str, Any]:
            return {"error": {"code": "refused", "message": "unit not allowed"}}

    old = transport.use(Refusing())
    try:
        r = api_as(people["a"]).post(*log_read("/logs/", stg), format="json")
    finally:
        transport.use(old)
    assert (
        r.json()["state"] == "setup_needed"
        and "allow_log_units" in r.json()["setup"]
        and "odoo-17.service" in r.json()["setup"]
    )


def test_an_unreachable_agent_is_a_clear_503(world, people):
    stg = world.envs["A1-stg"]
    serve(stg)
    old = transport.use(transport.BusTransport(timeout=0.2))
    try:
        r = api_as(people["a"]).post(*log_read("/logs/", stg), format="json")
    finally:
        transport.use(old)
    assert r.status_code == 503 and r.json()["reason"] == "no_reply"


# ------------------------------------------------------------------- (c) nothing is stored
def all_text() -> str:
    """Every row of every table, as text."""
    out: list[str] = []
    with connection.cursor() as c:
        for table in connection.introspection.table_names():
            c.execute(f'SELECT t::text FROM "{table}" t')
            out.extend(r[0] for r in c.fetchall())
    from django.core.cache import cache

    with connection.cursor() as c:  # the cache table keeps its values pickled and base64: read them
        table = cache._table  # type: ignore[attr-defined]
        c.execute(f'SELECT value FROM "{table}"')
        out.extend(base64.b64decode(r[0]).decode("latin-1") for r in c.fetchall())
    return "\n".join(out)


def drive(client: Any, env: Any) -> None:
    for route in (
        log_read("/logs/", env),
        log_read("/logs/", env, cursor="c0", text="boom"),
        log_read("context", env, at=1766397600000),
        log_read("export", env),
    ):
        assert client.post(*route, format="json").status_code == 200, route


def test_no_log_line_reaches_any_table_the_cache_the_audit_or_our_own_log(
    world, people, fake, caplog
):
    from django.core.cache import cache

    caplog.set_level(0)
    stg = world.envs["A1-stg"]
    serve(stg)
    cache.set("probe", "x")  # make sure the cache table exists
    drive(api_as(people["a"]), stg)
    assert MARKER not in all_text()
    assert MARKER not in caplog.text
    assert AuditEvent.objects.filter(action="monitoring.logs_viewed").exists()  # who looked is kept
    assert AuditEvent.objects.filter(action="monitoring.logs_exported").exists()


@pytest.mark.django_db(transaction=True)
def test_the_same_through_the_real_transport(world, people, caplog):
    caplog.set_level(0)
    stg = world.envs["A1-stg"]
    agent = serve(stg)
    reply = {
        "reply": {
            "lines": [{"severity": "info", "text": f"{MARKER} {'y' * 500}"}] * 40,
            "cursor": "c1",
        }
    }
    old = transport.use(transport.BusTransport(timeout=5))
    try:
        for route in (log_read("/logs/", stg), log_read("export", stg)):
            t = threading.Thread(target=lambda: _agent_once(agent.pk, reply))
            t.start()
            r = api_as(people["a"]).post(*route, format="json")
            t.join()
            assert r.status_code == 200 and MARKER in r.content.decode(), route
    finally:
        transport.use(old)
    assert MARKER not in all_text() and MARKER not in caplog.text


def _agent_once(agent_id: UUID | str, reply: dict[str, Any]) -> None:
    try:
        found = next_request(agent_id)
        transport.publish_reply(agent_id, found["id"], json.dumps(reply).encode())
    finally:
        connection.close()


def test_the_only_table_for_logs_is_the_request_row_and_it_has_no_place_for_a_line():
    assert [m for m in apps.get_models() if m.__module__.startswith("monitoring.logs")] == []
    assert [
        t
        for t in connection.introspection.table_names()
        if "log" in t and t.startswith("monitoring_")
    ] == ["monitoring_logrequest"]  # parameters of a read, deleted when it is taken or expires


# --------------------------------------------------------------------- the agent's routes
@override_settings(ROOT_URLCONF="shiso.live_urls")
def test_the_agent_posts_its_reply_to_a_route_and_it_goes_on_the_bus(world):
    agent, client = make_agent()
    body = {"reply": {"lines": [{"severity": "info", "text": f"{MARKER} hi"}]}}
    rid = "a" * 16
    claimed(agent, rid)
    claimed(agent, "b" * 16)
    with subscribe([transport.reply_channel(agent.pk, rid)]) as sub:
        r = client.post(f"/agent/v1/logs/{rid}/reply", body)
        got = [m for _c, m in sub.messages(0.5)]
    assert r.status_code == 204, r.content
    a = Assembler()
    for m in got:
        a.add(m)
    assert json.loads(a.join()) == body
    assert MARKER not in all_text()
    bad = client.post(
        f"/agent/v1/logs/{'b' * 16}/reply",
        {"reply": {"lines": [{"severity": "loud", "text": "x"}]}},
    )
    assert bad.status_code == 400  # the schema holds


def claimed(agent: Any, rid: str) -> None:
    """A request the agent's poll has taken (the route accepts a reply only for such a request)."""
    LogRequest.objects.create(
        request_id=rid,
        agent=agent,
        params={"kind": "file"},
        expires_at=timezone.now() + timedelta(60),
    )
    found = transport.claim(agent.pk)
    assert found and found["id"] == rid


@pytest.mark.parametrize("model", ["tenancy.Environment", "discovery.Resource"])
def test_the_logs_tab_is_in_both_forms(model, people):
    body = api_as(people["admin"]).get(f"/api/v1/views/{model}").content
    assert b"logs_tab" in body and b"logs_panel" in body
