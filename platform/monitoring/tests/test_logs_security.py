# ruff: noqa: F811
"""Who may read which log, and what a read may cost: sources on shared servers, containers by name,
cursors and the audit, search text and addresses, refusals at once, held polls, claimed replies."""

import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import UUID

import pytest
from django.conf import settings
from django.db import connection
from django.test import override_settings
from django.utils import timezone
from django.utils.module_loading import import_string
from rest_framework.test import APIClient

from base.accounts.models import IdempotencyRecord
from base.audit.models import AuditEvent, ServerError
from base.tests.agents_helpers import signed_headers
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import make_user as authority_user
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as
from base.tracking import track
from discovery.models import Relation, Resource, Scan
from fleet.tests.agents_helpers import make_agent, make_operation
from monitoring.logs import live, transport
from monitoring.models import LogRequest
from monitoring.tests.test_logs import MARKER, Fake, fake, log_read, people  # noqa: F401

pytestmark = pytest.mark.django_db
LIVE = "shiso.live_urls"
REQUEST = {"kind": "file", "ref": "/x", "limit": 5}


def KEYS(response: Any) -> set[str]:
    return {s["key"] for s in response.json()["sources"]}


def sources_url(env: Any) -> str:
    return f"/api/v1/monitoring/logs/sources/?subject=environment:{env.pk}"


# ----------------------------------------------------------------------------- shared servers
class Server:
    """One host with one agent; databases, Odoo runtimes and a proxy route placed on it."""

    def __init__(self) -> None:
        self.agent, _ = make_agent()
        known = (timezone.now() - timedelta(days=1)).isoformat()
        self.scan = Scan.objects.create(
            operation=make_operation(), host=self.agent.host, state="succeeded",
            probes={"edge.nginx": {"status": "ok", "unread": [], "known_since": known}},
            finished_at=timezone.now(),
        )  # fmt: skip
        self.now = timezone.now()
        self.n = 0
        self.linked: Resource | None = None  # what the proxy's first site leads to

    def route(self, to: Resource | None = None, basis: str = "proxy_port") -> Resource:
        """A site of the web proxy: `to` is the Odoo it leads to, None one nobody knows."""
        self.n += 1
        route = self.res("route", "route", flavor="nginx")
        if to:
            Relation.objects.create(
                kind="routes_to", source=route, target=to, basis=basis, last_scan=self.scan
            )
        return route

    def res(self, kind: str, identity: str, **kw: Any) -> Resource:
        return Resource.objects.create(
            kind=kind, identity=f"{identity}-{self.n}", name=identity, host=self.agent.host,
            first_seen=self.now, last_seen=self.now, first_scan=self.scan,
            last_scan=self.scan, **{"state": "adopted", **kw},
        )  # fmt: skip

    def database(self, env: Any, state: str = "adopted") -> Resource:
        self.n += 1
        return self.res("database", "db", environment=env, state=state)

    def container(self, name: str, *databases: Resource, state: str = "adopted") -> Resource:
        """An Odoo container; discovery keeps its name in `status` (the identity is the service)."""
        self.n += 1
        runtime = self.res("runtime", "compose:acme/odoo", status={"container": name},
                           flavor="compose", state=state)  # fmt: skip
        self.serves(runtime, databases)
        return runtime

    def runtime(self, unit: str, *databases: Resource) -> Resource:
        self.n += 1
        runtime = self.res("runtime", unit, attributes={"unit": unit}, flavor="systemd")
        self.serves(runtime, databases)
        if self.linked is None:  # the first one is behind the web proxy
            self.linked = runtime
            self.route(runtime)
        return runtime

    def serves(self, runtime: Resource, databases: Any) -> None:
        """The databases, on a PostgreSQL server the scan knows for certain."""
        server = self.res("postgres_server", f"pg@h{self.agent.host_id}/{runtime.name}:5432")
        basis = "local" if runtime.flavor == "systemd" else "compose_service"
        Relation.objects.create(
            kind="uses_server", source=runtime, target=server, basis=basis, last_scan=self.scan
        )
        for database in databases:
            Relation.objects.create(
                kind="serves", source=runtime, target=database, basis="t", last_scan=self.scan
            )


@pytest.fixture
def stg(world):  # noqa: F811
    return world.envs["A1-stg"]


def test_the_logs_tab_says_that_an_old_agent_is_the_reason(world, people):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-stg.service", server.database(stg))
    page = f"/api/v1/models/tenancy.environment/{stg.pk}"

    def notice(who: str) -> Any:
        return api_as(people[who]).get(page).json()["logs"].get("notice")

    assert notice("a") is None
    server.scan.probes = {"edge.nginx": {"status": "ok"}, "agent": {"status": "ok", "old": True}}
    server.scan.save()
    for who in ("a", "admin"):
        assert "Update the agent" in notice(who)


def test_two_clients_on_one_server_see_only_their_own_odoo_and_no_whole_server_logs(
    world,
    people,  # noqa: F811
):
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    db_a, db_b = server.database(a), server.database(b)
    server.runtime("odoo-a.service", db_a)
    server.runtime("odoo-b.service", db_b)
    assert KEYS(api_as(people["a"]).get(sources_url(a))) == {"odoo:odoo-a.service"}
    assert KEYS(api_as(people["b"]).get(sources_url(b))) == {"odoo:odoo-b.service"}
    admin = KEYS(api_as(people["admin"]).get(sources_url(a)))
    assert {"postgres", "proxy_error", "proxy_access"} <= admin


def test_staging_and_production_on_one_server_hide_whole_server_logs_from_staging_readers(
    world,
    people,  # noqa: F811
):
    stg, prod = world.envs["A1-stg"], world.envs["A1-prod"]
    server = Server()
    db_stg, db_prod = server.database(stg), server.database(prod)
    server.runtime("odoo-stg.service", db_stg)
    server.runtime("odoo-prod.service", db_prod)
    keys = KEYS(api_as(people["a"]).get(sources_url(stg)))
    assert keys == {"odoo:odoo-stg.service"}  # the developer's level does not reach production
    assert "proxy_error" in KEYS(api_as(people["admin"]).get(sources_url(stg)))


def test_one_client_alone_on_a_server_keeps_its_logs(world, people):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-stg.service", server.database(stg))
    keys = KEYS(api_as(people["a"]).get(sources_url(stg)))
    assert keys == {"odoo:odoo-stg.service", "proxy_error", "proxy_access"}
    # the agent's own log and PostgreSQL's are for administrators


def test_an_unassigned_database_hides_whole_server_logs_except_from_administrators(
    world,
    people,  # noqa: F811
):
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-stg.service", server.database(stg))
    server.database(None)  # a database nobody has assigned to an environment
    assert "proxy_error" not in KEYS(api_as(people["a"]).get(sources_url(stg)))
    assert "proxy_error" in KEYS(api_as(people["admin"]).get(sources_url(stg)))


def test_a_database_nobody_adopted_yet_hides_whole_server_logs_too(world, people):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-stg.service", server.database(stg))
    api = api_as(people["a"])
    assert "proxy_error" in KEYS(api.get(sources_url(stg)))
    found = server.database(None, state="candidate")  # another client's, found by the last scan
    assert KEYS(api.get(sources_url(stg))) == {"odoo:odoo-stg.service"}
    assert "proxy_error" in KEYS(api_as(people["admin"]).get(sources_url(stg)))
    found.state = "rejected"  # looked at and left out: it is still on the server
    found.save()
    track(found, None)
    assert "proxy_error" not in KEYS(api.get(sources_url(stg)))
    found.state = "gone"
    found.save()
    track(found, None)
    assert "proxy_error" in KEYS(api.get(sources_url(stg)))


def test_an_odoo_runtime_whose_databases_are_unknown_hides_whole_server_logs(world, people):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-stg.service", server.database(stg))
    server.runtime("odoo-x.service")  # its configuration could not be read
    assert KEYS(api_as(people["a"]).get(sources_url(stg))) == {"odoo:odoo-stg.service"}


def test_a_proxy_that_serves_anything_unknown_hides_its_logs(world, people):  # noqa: F811
    """A site that leads to another machine, or to nothing known, may be anybody's: its visitors
    are in the same log."""
    stg = world.envs["A1-stg"]
    server = Server()
    odoo = server.runtime("odoo-stg.service", server.database(stg))
    api = api_as(people["a"])
    assert "proxy_access" in KEYS(api.get(sources_url(stg)))
    unknown: list[tuple[Resource | None, str]] = [(None, ""), (odoo, "proxy_port_elsewhere")]
    for leads_to, basis in unknown:
        site = server.route(leads_to, basis)
        assert KEYS(api.get(sources_url(stg))) == {"odoo:odoo-stg.service"}
        assert "proxy_access" in KEYS(api_as(people["admin"]).get(sources_url(stg)))
        site.state = "gone"
        site.save()
        track(site, None)
        # its visitors' lines are older than the time the next scan sets (test_proxy_log_since)
        assert "proxy_access" in KEYS(api.get(sources_url(stg)))
    old = server.route(odoo)  # it led to this Odoo in an earlier scan, and does not now
    old.last_scan = Scan.objects.create(operation=make_operation(), host=server.agent.host)
    old.save()
    assert KEYS(api.get(sources_url(stg))) == {"odoo:odoo-stg.service"}


@pytest.mark.parametrize("route", ["/logs/", "context", "export"])
@pytest.mark.parametrize("source", ["postgres", "proxy_error", "proxy_access"])
def test_a_log_of_the_whole_server_is_for_administrators(world, people, fake, route, source):  # noqa: F811
    """Whoever else uses this PostgreSQL, a scan of the server cannot tell; nor can one whose agent
    does not say what it read of the web proxy's configuration."""
    stg = world.envs["A1-stg"]
    server = Server()
    server.scan.probes = {"edge.nginx": {"status": "ok"}}
    server.scan.save()
    server.runtime("odoo-stg.service", server.database(stg))
    api = api_as(people["a"])
    assert KEYS(api.get(sources_url(stg))) == {"odoo:odoo-stg.service"}
    read = log_read(route, stg, source=source, at=1766397600000)
    assert api.post(*read, format="json").status_code == 404
    assert not fake.asked
    assert api_as(people["admin"]).post(*read, format="json").status_code == 200


@pytest.mark.parametrize("route", ["/logs/", "context", "export"])
@pytest.mark.parametrize("source", ["odoo:odoo-a.service", "proxy_error"])
def test_access_withdrawn_while_the_server_answers_shows_nothing(world, people, route, source):  # noqa: F811
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    server.runtime("odoo-a.service", server.database(a))
    server.runtime("odoo-b.service", server.database(b))
    both = authority_user("both")
    grants = {
        "odoo:odoo-a.service": grant(both, "developer", client=world.a),
        "proxy_error": grant(both, "developer", client=world.b),  # only the shared log needs it
    }

    class Withdrawing(Fake):
        def read(self, *asked: Any, **by: Any) -> dict[str, Any]:
            grants[source].delete()
            return super().read(*asked, **by)

    old = transport.use(Withdrawing())
    try:
        r = api_as(both).post(*log_read(route, a, source=source, at=1766397600000), format="json")
    finally:
        transport.use(old)
    assert r.status_code == 404 and MARKER not in r.content.decode()


def test_the_export_shows_control_characters_and_marks_the_lines_of_one_record(world, people):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))

    class Answers:
        def read(self, *asked: Any, **by: Any) -> dict[str, Any]:
            text = "first \x1b[2J \u202e end\r\n[critical] second\u2028[critical] third\x85\tété"
            return {"reply": {"lines": [{"severity": "info", "text": text}]}}

    old = transport.use(Answers())
    try:
        r = api_as(people["a"]).post(*log_read("export", stg), format="json")
    finally:
        transport.use(old)
    assert r.content.decode() == (
        "[info] first \\x1b[2J \\u202e end\\r\n"
        "    [critical] second\\u2028[critical] third\\x85\tété\n"
    )


DISGUISED = "a\u00adb\u061cc\u180ed\u200be\u200df\u200fg\u2060h\u206fi\ufeffj\u202ek\tété\n  next"


@pytest.mark.parametrize("route", ["/logs/", "context", "export"])
def test_characters_nobody_sees_are_written_out_everywhere(world, people, route):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))

    class Answers:
        def read(self, *asked: Any, **by: Any) -> dict[str, Any]:
            return {"reply": {"lines": [{"severity": "info", "text": DISGUISED}]}}

    old = transport.use(Answers())
    try:
        r = api_as(people["a"]).post(*log_read(route, stg, at=1766397600000), format="json")
    finally:
        transport.use(old)
    first = "a\\xadb\\u061cc\\u180ed\\u200be\\u200df\\u200fg\\u2060h\\u206fi\\ufeffj\\u202ek\tété"
    if route == "export":
        assert r.content.decode() == f"[info] {first}\n      next\n"
    else:
        assert r.json()["lines"] == [{"severity": "info", "text": f"{first}\n  next"}]


# ------------------------------------------------------------- containers, by name
def on_its_page(person: Any, runtime: Resource) -> set[str]:
    page = api_as(person).get(f"/api/v1/models/discovery.resource/{runtime.pk}").json()
    return {s["key"] for s in page["logs"]["sources"]}


def test_a_container_runtime_is_a_source_by_its_name(world, people, fake):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    runtime = server.container("acme-odoo-1", server.database(stg))
    api = api_as(people["a"])
    r = api.get(sources_url(stg))
    assert {"key": "container:acme-odoo-1", "label": "Odoo (acme-odoo-1)"} in r.json()["sources"]
    assert (
        api.post(
            *log_read("/logs/", stg, source="container:acme-odoo-1"), format="json"
        ).status_code
        == 200
    )
    asked = fake.asked[-1][1]
    assert (asked["kind"], asked["ref"]) == ("container", "acme-odoo-1")  # a name, never an ID
    host = f"/api/v1/monitoring/logs/sources/?subject=host:{server.agent.host_id}"
    assert KEYS(api_as(people["admin"]).get(host)) == {"agent"}
    assert on_its_page(people["admin"], runtime) == {"container:acme-odoo-1"}


def test_two_clients_on_one_docker_host_see_only_their_own_container(world, people, fake):  # noqa: F811
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    server.container("a-odoo-1", server.database(a))
    server.container("b-odoo-1", server.database(b))
    api = api_as(people["a"])
    assert KEYS(api.get(sources_url(a))) == {"container:a-odoo-1"}
    assert KEYS(api_as(people["b"]).get(sources_url(b))) == {"container:b-odoo-1"}
    for route in ("/logs/", "context", "export"):
        r = api.post(
            *log_read(route, a, source="container:b-odoo-1", at=1766397600000), format="json"
        )
        assert r.status_code == 404, route
    assert not fake.asked


def test_a_container_serving_two_environments_or_unknown_databases_is_not_offered_to_one(
    world,
    people,  # noqa: F811
):
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    server.container("both-odoo-1", server.database(a), server.database(b))
    assert "container:both-odoo-1" not in KEYS(api_as(people["a"]).get(sources_url(a)))
    assert "container:both-odoo-1" in KEYS(api_as(people["admin"]).get(sources_url(a)))


def test_a_name_another_container_took_over_is_not_offered_to_its_old_owner(world, people):  # noqa: F811
    """Client A's container is gone and client B's has its name now: A's adopted runtime still
    carries the name until somebody releases it, and the helper would read B's log."""
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    server.container("odoo", server.database(a))
    api = api_as(people["a"])
    assert "container:odoo" in KEYS(api.get(sources_url(a)))
    taken = server.container("odoo", server.database(b), state="candidate")
    assert "container:odoo" not in KEYS(api.get(sources_url(a)))
    taken.relations_out.all().delete()  # found, and what it serves is not known
    assert "container:odoo" not in KEYS(api.get(sources_url(a)))
    assert "container:odoo" in KEYS(api_as(people["admin"]).get(sources_url(a)))


def test_a_service_with_several_containers_is_no_source(world, people, fake):  # noqa: F811
    """Only the first container's name is recorded, so its log would pass for the whole service's.
    It still counts as an owner of that name."""
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    scaled = server.container("odoo", server.database(a))
    scaled.status["containers"] = 2
    scaled.save()
    host = f"/api/v1/monitoring/logs/sources/?subject=host:{server.agent.host_id}"
    admin = api_as(people["admin"])
    assert "container:odoo" not in KEYS(api_as(people["a"]).get(sources_url(a)))
    assert KEYS(admin.get(host)) == {"agent"}
    assert on_its_page(people["admin"], scaled) == set()
    server.container("odoo", server.database(b))
    assert "container:odoo" not in KEYS(api_as(people["b"]).get(sources_url(b)))
    assert not fake.asked


def test_a_container_without_a_recorded_name_is_no_source(world, people):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.container("", server.database(stg))
    assert not {k for k in KEYS(api_as(people["a"]).get(sources_url(stg))) if ":" in k}


@pytest.mark.parametrize(
    ("code", "status"), [("refused", 200), ("not_found", 503), ("unavailable", 503)]
)
def test_only_a_container_that_is_not_allowed_says_which_line_to_add(world, people, code, status):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.container("acme-odoo-1", server.database(stg))

    class Answers:
        def read(self, agent_id: Any, request: Any, by: Any = None) -> dict[str, Any]:
            return {"error": {"code": code, "message": "container not allowed"}}

    old = transport.use(Answers())
    try:
        r = api_as(people["a"]).post(
            *log_read("/logs/", stg, source="container:acme-odoo-1"), format="json"
        )
    finally:
        transport.use(old)
    assert r.status_code == status, r.content
    if code == "refused":
        assert r.json()["state"] == "setup_needed"
        assert r.json()["setup"] == (
            'Add "acme-odoo-1" to allow_log_containers in /etc/shiso-agent/helper.toml, '
            "then restart shiso-agent-helper."
        )
    else:  # the line may be there already: say what is wrong instead
        assert r.json()["reason"] == code and "helper.toml" not in r.json()["message"]


def test_an_odoo_runtime_serving_two_environments_is_not_offered_to_one_of_them(
    world,
    people,  # noqa: F811
):
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    server.runtime("odoo-both.service", server.database(a), server.database(b))
    assert "odoo:odoo-both.service" not in KEYS(api_as(people["a"]).get(sources_url(a)))
    assert "odoo:odoo-both.service" in KEYS(api_as(people["admin"]).get(sources_url(a)))


def test_permission_withdrawn_between_polls_closes_the_source_on_every_route(
    world,
    people,
    fake,  # noqa: F811
):
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    server = Server()
    server.runtime("odoo-a.service", server.database(a))
    server.runtime("odoo-b.service", server.database(b))
    both = authority_user("both")
    grant(both, "developer", client=world.a)
    second = grant(both, "developer", client=world.b)
    api = api_as(both)
    routes = [
        log_read("/logs/", a, source="proxy_error"),
        log_read("context", a, source="proxy_error", at=1766397600000),
        log_read("export", a, source="proxy_error"),
    ]
    assert [api.post(*r, format="json").status_code for r in routes] == [200, 200, 200]
    second.delete()  # between two polls
    assert [api.post(*r, format="json").status_code for r in routes] == [404, 404, 404]
    assert "proxy_error" not in KEYS(api.get(sources_url(a)))


# ---------------------------------------------------------------------------------- cursor
def viewed() -> int:
    return AuditEvent.objects.filter(action="monitoring.logs_viewed").count()


def test_only_a_cursor_issued_to_this_person_for_this_source_skips_the_audit(
    world,
    people,
    fake,  # noqa: F811
):
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    other_dev = authority_user("deva2")
    grant(other_dev, "developer", client=world.a)
    api = api_as(people["a"])
    first = api.post(*log_read("/logs/", stg), format="json").json()
    token = first["cursor"]
    assert token != "c1"  # the browser holds the platform's cursor, not the agent's
    assert viewed() == 1
    assert (
        api.post(*log_read("/logs/", stg, cursor=token), format="json").status_code == 200
    )  # a tail poll
    assert viewed() == 1 and fake.asked[-1][1]["cursor"] == "c1"  # the agent gets its own back
    for forged, who in (
        ("c1", people["a"]),  # the agent's raw cursor, or one made by hand
        (token + "x", people["a"]),  # altered
        (token, other_dev),  # another person's
    ):
        before = viewed()
        assert (
            api_as(who).post(*log_read("/logs/", stg, cursor=forged), format="json").status_code
            == 200
        )
        assert viewed() == before + 1, forged
        assert "cursor" not in fake.asked[-1][1]  # a forged cursor reads as a new read
    before = viewed()  # the same cursor for another source
    api.post(*log_read("/logs/", stg, source="proxy_error", cursor=token), format="json")
    assert viewed() == before + 1


# ------------------------------------------------------------------------------ the filter
def test_the_audit_says_a_text_filter_was_used_and_never_what_it_was(
    world,
    people,
    fake,  # noqa: F811
):
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    api = api_as(people["a"])
    api.post(
        *log_read("/logs/", stg, text="hunter2-needle", severity="error", since=1, until=3600),
        format="json",
    )
    api.post(*log_read("/logs/", stg, regex="needle.*"), format="json")
    first, second = AuditEvent.objects.filter(action="monitoring.logs_viewed").order_by("id")
    assert first.detail["text_search"] is True and first.detail["min_severity"] == "error"
    assert first.detail["since"] == 1 and first.detail["source"] == "odoo:odoo-17.service"
    assert second.detail["regex_search"] is True
    assert "needle" not in json.dumps([first.detail, second.detail])


# --------------------------------------------------------------- the search text and addresses
SEARCHES: list[tuple[str, dict[str, Any]]] = [
    ("/logs/", {"text": "needle-x"}),
    ("/logs/", {"regex": "needle-x"}),
    ("export", {"text": "needle-x"}),
    ("context", {"at": 1766397600000, "text": "needle-x"}),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("kind", "search"), SEARCHES)
def test_a_failed_read_leaves_no_search_text_in_the_server_errors(world, people, kind, search):  # noqa: F811
    """An address goes to the proxy's log and to the stored server error; the text is in neither."""
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))

    class Broken:
        def read(self, agent_id: Any, request: Any, by: Any = None) -> dict[str, Any]:
            raise RuntimeError("the transport broke")

    api = APIClient(raise_request_exception=False)
    api.force_login(people["a"], backend="django.contrib.auth.backends.ModelBackend")
    path, body = log_read(kind, stg, **search)
    old = transport.use(Broken())
    try:
        r = api.post(path, body, format="json")
    finally:
        transport.use(old)
    assert r.status_code == 500, r.content
    rows = list(ServerError.objects.values())
    assert [row["path"] for row in rows] == [path]
    assert "needle-x" not in str(rows) + r.content.decode()


def test_a_read_with_its_parameters_in_the_address_is_refused(world, people, fake):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    for kind, search in SEARCHES:
        path, body = log_read(kind, stg, **search)
        assert api_as(people["a"]).get(path, body).status_code == 405, kind
        # a body is needed: an address with everything in it, posted, reads nothing
        assert api_as(people["a"]).post(f"{path}?{urlencode(body)}").status_code == 400, kind
    assert not fake.asked


def test_a_read_needs_the_csrf_token_and_stores_no_answer_for_a_retry(world, people, fake):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    strict = APIClient(enforce_csrf_checks=True)
    strict.force_login(people["a"], backend="django.contrib.auth.backends.ModelBackend")
    for kind, search in SEARCHES:
        path, body = log_read(kind, stg, **search)
        r = strict.post(path, body, format="json")
        assert r.status_code == 403 and "CSRF" in r.json()["detail"], kind
        assert not fake.asked
    for kind, search in SEARCHES:
        path, body = log_read(kind, stg, **search)
        r = api_as(people["a"]).post(path, body, format="json", HTTP_IDEMPOTENCY_KEY="same-key")
        assert r.status_code == 200, (kind, r.content)
    assert len(fake.asked) == len(SEARCHES)  # each one asked the server: none was replayed
    assert not IdempotencyRecord.objects.exists()  # it would keep the log lines


@pytest.mark.parametrize(
    "bad",
    [
        [],
        "text",
        {"subject": 5},
        {"subject": ["environment:1"]},
        {"subject": "client:1"},
        {"since": "soon"},
        {"limit": {"a": 1}},
        {"until": 10**400},
        {"text": "a\x00b"},
        {"text": ["a"]},
        {"at": -1},
    ],
)
def test_a_body_that_is_not_a_read_is_a_400_and_asks_nobody(world, people, fake, bad):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    path, body = log_read("context" if "at" in bad else "/logs/", stg)
    r = api_as(people["a"]).post(path, {**body, **bad} if isinstance(bad, dict) else bad, "json")
    assert r.status_code == 400, r.content
    assert not fake.asked


def test_the_search_text_reaches_the_agent_as_it_was_typed(world, people, fake):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    r = api_as(people["a"]).post(*log_read("/logs/", stg, text="  two  words "), format="json")
    assert r.status_code == 200 and fake.asked[-1][1]["text"] == "  two  words "


# -------------------------------------------------------------------------- not live, busy
def test_a_server_that_is_not_live_is_refused_at_once_and_asks_nobody(
    world,
    people,
    fake,  # noqa: F811
):
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    server.agent.last_seen = timezone.now() - timedelta(hours=1)
    server.agent.save()
    started = time.monotonic()
    r = api_as(people["a"]).post(*log_read("/logs/", stg), format="json")
    assert r.status_code == 503 and r.json()["reason"] == "agent_offline", r.content
    assert "offline" in r.json()["message"].lower()
    assert time.monotonic() - started < 2 and not fake.asked


@pytest.mark.django_db(transaction=True)
def test_a_read_over_a_cap_is_refused_before_it_waits(world, people, monkeypatch):  # noqa: F811
    """Each waiting read holds a thread of the web process. The rows stand for the reads that wait;
    a read that would wait too says so instead of waiting."""
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    api = api_as(people["a"])

    def waiting(n: int, who: Any = None, agent: Any = None) -> list[LogRequest]:
        agent = agent or make_agent()[0]  # another server: these caps are over all of them
        return [
            LogRequest.objects.create(
                request_id=UUID(int=LogRequest.objects.count() + 1).hex[-16:],
                agent=agent,
                requested_by=who,
                params={},
                expires_at=timezone.now() + timedelta(seconds=60),
            )
            for _ in range(n)
        ]

    class Waited(Exception):
        pass

    def waits(self: Any, timeout: float) -> Any:
        raise Waited

    monkeypatch.setattr("base.bus.Subscription.messages", waits)

    def places() -> int:
        return LogRequest.objects.filter(expires_at__gt=timezone.now()).count()

    def read() -> str:
        before = places()
        try:
            r = api.post(*log_read("/logs/", stg), format="json")
        except Waited:
            return "waits"
        finally:
            assert places() == before  # its own row is gone again
        assert r.status_code == 503 and "try again" in r.json()["message"], r.content
        return str(r.json()["reason"])

    assert read() == "waits"
    mine = waiting(transport.MAX_WAITING_PER_PERSON, people["a"])
    assert read() == "busy"
    mine.pop().delete()
    assert read() == "waits"
    others = waiting(transport.MAX_WAITING - len(mine), people["b"])
    assert read() == "busy"  # below the person's own cap, and every place is taken
    others[0].expires_at = timezone.now()  # left by a process that died
    others[0].save()
    assert read() == "waits"
    LogRequest.objects.all().delete()
    here = waiting(transport.MAX_WAITING_PER_SERVER, people["b"], server.agent)
    assert transport.MAX_WAITING_PER_SERVER < transport.MAX_WAITING
    assert read() == "busy"  # places are free, and one slow server does not take them all
    here.pop().delete()
    assert read() == "waits"


@pytest.mark.django_db(transaction=True)
def test_two_reads_cannot_both_take_the_last_place(world):  # noqa: F811
    agent, _ = make_agent()
    others = [make_agent()[0] for _ in range(2)]
    for i in range(transport.MAX_WAITING - 1):  # no server is at its own limit
        transport._admit(others[i % 2].pk, f"{i:016x}", {}, None)
    results: list[str] = []
    counted, save = threading.Barrier(2), LogRequest.save

    def held(row: LogRequest, **kw: Any) -> None:
        """After the count, before the row: two reads meet here only if nothing keeps them apart."""
        with contextlib.suppress(threading.BrokenBarrierError):
            counted.wait(1)
        save(row, **kw)

    def take(i: int) -> None:
        try:
            transport._admit(agent.pk, f"{100 + i:016x}", {}, None)
            results.append("in")
        except transport.LogsUnavailable:
            results.append("busy")
        finally:
            connection.close()

    threads = [threading.Thread(target=take, args=(i,)) for i in range(4)]
    with patch.object(LogRequest, "save", held):
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
    assert sorted(results) == ["busy", "busy", "busy", "in"]


def test_waiting_reads_leave_threads_of_one_web_process_free():
    """The production command, with the fewest processes there can be: one."""
    text = (Path(settings.BASE_DIR).parent / "deploy" / "prod" / "compose.yaml").read_text()
    command = next(line for line in text.splitlines() if '"gunicorn"' in line)
    found = re.search(r'"--threads", "(\d+)"', command)
    assert found, "without threads one waiting read holds the whole process"
    assert transport.MAX_WAITING <= int(found[1]) - 4
    options = cast(Any, settings.DATABASES["default"]["OPTIONS"])
    assert int(found[1]) <= options["pool"]["max_size"]


# --------------------------------------------------------------------- functional: revoked agent
def test_a_revoked_agent_after_re_enrolment_is_never_the_one_asked(
    world,
    people,
    fake,  # noqa: F811
):
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))
    live = server.agent
    make_agent(host=live.host, id=UUID(int=1), revoked_at=timezone.now())  # sorts before it
    assert api_as(people["a"]).post(*log_read("/logs/", stg), format="json").status_code == 200
    assert fake.asked[-1][0] == live.pk


# ----------------------------------------------------------------- held polls, real ASGI app
def headers_of(key: Any, agent: Any, path: str) -> list[tuple[bytes, bytes]]:
    meta = signed_headers(key, str(agent.pk), "GET", path)
    out = [(k.removeprefix("HTTP_").replace("_", "-").lower().encode(), v.encode())
           for k, v in meta.items()]  # fmt: skip
    return [*out, (b"host", b"testserver")]


async def asgi_get(app: Any, path: str, headers: list[tuple[bytes, bytes]]) -> dict[str, Any]:
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "path": path, "raw_path": path.encode(), "query_string": b"", "headers": headers,
        "server": ("testserver", 80), "client": ("127.0.0.1", 5000), "scheme": "http",
        "root_path": "",
    }  # fmt: skip
    seen = {"sent": False}
    result: dict[str, Any] = {"status": None, "headers": {}}

    async def receive() -> dict[str, Any]:
        if not seen["sent"]:
            seen["sent"] = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()  # the agent stays connected
        raise AssertionError

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            result["status"] = message["status"]
            result["headers"] = {k.decode(): v.decode() for k, v in message["headers"]}

    await app(scope, receive, send)
    return result


@pytest.mark.django_db(transaction=True)
def test_forty_held_polls_through_the_real_asgi_application_do_not_hold_the_pool(monkeypatch):
    from django.core.asgi import get_asgi_application

    # a main worker that an earlier test started in this process has made the pool larger
    monkeypatch.setitem(connection.settings_dict["OPTIONS"]["pool"], "max_size", 10)
    connection.close()
    cast(Any, connection).close_pool()  # a pool of 10 that no earlier test left connections in
    agents = [make_agent() for _ in range(40)]
    path = "/agent/v1/logs/next"
    seen: dict[str, Any] = {}
    live_middleware = getattr(settings, "LIVE_MIDDLEWARE", settings.MIDDLEWARE)

    async def main() -> list[dict[str, Any]]:
        app = get_asgi_application()
        polls = [
            asyncio.create_task(asgi_get(app, path, headers_of(client.key, agent, path)))
            for agent, client in agents
        ]
        deadline = time.monotonic() + 30
        while len(live._current) < 40 and time.monotonic() < deadline:
            await asyncio.sleep(0.2)  # until every poll is past authentication and held
        seen["held"] = len(live._current)
        for _ in range(20):  # the last ones are still looking for a request once
            stats = cast(Any, connection).pool.get_stats()
            seen["in_use"] = stats["pool_size"] - stats["pool_available"]
            seen["waiting"] = stats.get("requests_waiting", 0)
            if seen["in_use"] <= 2 and not seen["waiting"]:
                break
            await asyncio.sleep(0.2)
        seen["still_held"] = len(live._current)
        return await asyncio.gather(*polls)

    with (
        override_settings(ROOT_URLCONF=LIVE, MIDDLEWARE=live_middleware),
        _short_polls(15),
    ):
        replies = asyncio.run(main())
    assert [r["status"] for r in replies] == [204] * 40, [r["status"] for r in replies]
    assert seen["held"] == seen["still_held"] == 40, seen
    assert seen["in_use"] <= 2 and seen["waiting"] == 0, seen  # held: no connection
    headers = {k.lower() for k in replies[0]["headers"]}
    assert {"content-security-policy", "x-frame-options", "x-content-type-options"} <= headers


class _short_polls:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def __enter__(self) -> None:
        self.old, transport.POLL_TIMEOUT = transport.POLL_TIMEOUT, self.seconds

    def __exit__(self, *exc: object) -> None:
        transport.POLL_TIMEOUT = self.old


def test_the_async_process_has_only_async_capable_middleware_and_keeps_the_header_ones():
    names = settings.LIVE_MIDDLEWARE
    assert all(import_string(n).async_capable for n in names), names
    assert "django.middleware.security.SecurityMiddleware" in names
    assert "shiso.middleware.ContentSecurityPolicyMiddleware" in names
    code = "import django;django.setup();from django.conf import settings as s;print(s.MIDDLEWARE)"
    env = {**os.environ, "SHISO_URLCONF": LIVE, "DJANGO_SETTINGS_MODULE": "shiso.settings"}
    run = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=env, capture_output=True, text=True,
        cwd=Path(settings.BASE_DIR),
    )  # fmt: skip
    assert run.returncode == 0, run.stderr[-600:]  # the process starts with only these
    assert run.stdout.strip() == str(settings.LIVE_MIDDLEWARE)


@pytest.mark.django_db(transaction=True)
def test_one_held_poll_per_agent_the_newer_one_ends_the_older():
    agent, _ = make_agent()

    async def main() -> tuple[float, Any]:
        first = asyncio.create_task(live.next_request(str(agent.pk)))
        await asyncio.sleep(0.5)
        second = asyncio.create_task(live.next_request(str(agent.pk)))
        started = time.monotonic()
        assert await first is None  # ended by the second, long before its own timeout
        ended = time.monotonic() - started
        await second
        return ended, None

    with _short_polls(4.0):
        ended, _ = asyncio.run(main())
    assert ended < 1.5, ended


@pytest.mark.django_db(transaction=True)
def test_a_wake_up_with_no_row_does_not_make_the_poll_spin():
    from base import bus

    agent, _ = make_agent()

    async def main() -> None:
        task = asyncio.create_task(live.next_request(str(agent.pk)))
        await asyncio.sleep(0.4)
        for events in list(bus.hub().waiting.values()):
            for event in events:
                event.set()  # one wake-up, and no row behind it
        await task

    with patch.object(transport, "claim", wraps=transport.claim) as claims, _short_polls(1.5):
        asyncio.run(main())
    assert claims.call_count <= 5, claims.call_count


# ----------------------------------------------------------- rows, claimed replies
@pytest.mark.django_db(transaction=True)
def test_an_expired_request_row_goes_at_expiry_even_when_nobody_reads():
    agent, _ = make_agent()
    LogRequest.objects.create(
        request_id="f" * 16, agent=agent, params={"text": "needle"},
        expires_at=timezone.now() - timedelta(seconds=1),
    )  # fmt: skip
    with _short_polls(0.3):
        asyncio.run(live.next_request(str(agent.pk)))  # the agent's own poll prunes it
    assert not LogRequest.objects.filter(request_id="f" * 16).exists()


@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=LIVE)
def test_a_reply_is_accepted_once_and_only_for_a_request_the_agent_claimed():
    from base.bus import subscribe

    agent, client = make_agent()
    body = {"reply": {"lines": [{"severity": "info", "text": "hi"}]}}
    LogRequest.objects.create(
        request_id="a" * 16, agent=agent, params=REQUEST,
        expires_at=timezone.now() + timedelta(seconds=60),
    )  # fmt: skip
    other, _ = make_agent()
    for rid in ("b" * 16, "a" * 16):  # never asked, and asked but not yet taken
        with subscribe([transport.reply_channel(agent.pk, rid)]) as sub:
            assert client.post(f"/agent/v1/logs/{rid}/reply", body).status_code == 400
            assert list(sub.messages(0.3)) == []
    taken = client.get("/agent/v1/logs/next").json()
    assert taken["id"] == "a" * 16
    assert LogRequest.objects.get(request_id="a" * 16).params == {}  # no search text kept
    with subscribe([transport.reply_channel(agent.pk, "a" * 16)]) as sub:
        assert client.post(f"/agent/v1/logs/{'a' * 16}/reply", body).status_code == 204
        assert len(list(sub.messages(0.5))) >= 1
        assert client.post(f"/agent/v1/logs/{'a' * 16}/reply", body).status_code == 400  # once
        assert list(sub.messages(0.3)) == []
    assert other.pk != agent.pk


# --------------------------------------------------------------------------- reply limits
def a_reply(kilobytes: int) -> dict[str, Any]:
    line = {"severity": "info", "text": "x" * 1000}
    return {"reply": {"lines": [line] * kilobytes}}


@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=LIVE)
def test_the_agent_body_cap_is_the_one_reply_limit_and_a_bigger_body_is_refused_unread():
    from base.bus import subscribe
    from fleet.agents import protocol

    agent, client = make_agent()
    LogRequest.objects.create(
        request_id="c" * 16, agent=agent, params=REQUEST,
        expires_at=timezone.now() + timedelta(seconds=60),
    )  # fmt: skip
    client.get("/agent/v1/logs/next")
    fits = a_reply(200)  # the agent keeps a reply under 200 KiB
    assert len(json.dumps(fits)) < protocol.MAX_BODY_BYTES
    with subscribe([transport.reply_channel(agent.pk, "c" * 16)]) as sub:
        assert client.post(f"/agent/v1/logs/{'c' * 16}/reply", fits).status_code == 204
        assert list(sub.messages(0.5))
    over = a_reply(300)
    assert len(json.dumps(over)) > protocol.MAX_BODY_BYTES
    assert client.post(f"/agent/v1/logs/{'c' * 16}/reply", over).status_code == 413
    # one stated limit: the route has no number of its own
    assert not hasattr(sys.modules["monitoring.logs_api"], "MAX_REPLY_BYTES")


@pytest.mark.django_db
def test_the_agents_too_large_answer_is_a_clear_message_not_setup_needed(world, people):  # noqa: F811
    stg = world.envs["A1-stg"]
    server = Server()
    server.runtime("odoo-17.service", server.database(stg))

    class TooLarge:
        def read(self, agent_id: Any, request: Any, by: Any = None) -> dict[str, Any]:
            return {"error": {"code": "too_large", "message": "The reply was too large."}}

    old = transport.use(TooLarge())
    try:
        r = api_as(people["a"]).post(*log_read("/logs/", stg), format="json")
    finally:
        transport.use(old)
    assert r.status_code == 503 and r.json()["reason"] == "too_large", r.content
    assert "too large" in r.json()["message"].lower()


@pytest.mark.django_db(transaction=True)
@override_settings(ROOT_URLCONF=LIVE)
def test_a_refused_reply_reaches_the_person_at_once_as_a_clear_message():
    agent, client = make_agent()
    got: list[Any] = []

    def ask() -> None:
        try:
            transport.BusTransport(timeout=10).read(agent.pk, REQUEST, by=None)
        except transport.LogsUnavailable as exc:
            got.append((exc.reason, exc.message))
        finally:
            connection.close()

    asker = threading.Thread(target=ask)
    asker.start()
    deadline = time.monotonic() + 3
    taken = None
    while taken is None and time.monotonic() < deadline:
        r = client.get("/agent/v1/logs/next")
        taken = r.json() if r.status_code == 200 else None
        time.sleep(0.1)
    assert taken
    started = time.monotonic()
    bad = {"reply": {"lines": [{"severity": "loud", "text": "x"}]}}  # not the schema
    assert client.post(f"/agent/v1/logs/{taken['id']}/reply", bad).status_code == 400
    asker.join(5)
    assert time.monotonic() - started < 3, "the person waited for a timeout"
    assert got and got[0][0] == "reply_refused" and "refused" in got[0][1].lower(), got
