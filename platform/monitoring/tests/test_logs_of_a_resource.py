"""The log on the page of a resource (`resource:<id>`): the record rules say who opens the page, and
the rules of the Environment's own Logs tab say who reads the log. `host:<id>` is the agent's own
log and nothing else."""

import re
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.tests.authority_helpers import grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.discovery_access_helpers import set_developer_level
from base.tests.invitations_grants_helpers import api_as
from base.tracking import track
from discovery.adoption import change_resource
from discovery.models import Resource
from monitoring.tests.test_logs import MARKER, PATHS, fake, log_read, people  # noqa: F401
from monitoring.tests.test_logs_security import Server
from monitoring.tests.test_proxy_log_since import agent as agent  # noqa: F401
from monitoring.tests.test_sites_gone import ago as ago  # noqa: F401
from monitoring.tests.test_sites_gone import server as server  # noqa: F401

pytestmark = pytest.mark.django_db
A_LOG = "odoo:a.service"


def codes(person: Any, resource: Any, source: str, subject: str = "") -> set[int]:
    """What every route answers this person: they never differ."""
    subject = subject or f"resource:{resource.pk}"
    return {
        api_as(person)
        .post(*log_read(p, resource, source, subject=subject, at=1766397600000), format="json")
        .status_code
        for p in PATHS
    }


def tab(person: Any, resource: Resource) -> Any:
    r = api_as(person).get(f"/api/v1/models/discovery.resource/{resource.pk}")
    return r.json() if r.status_code == 200 else None


def offered(person: Any, resource: Any) -> set[str]:
    page = tab(person, resource)
    assert page is not None
    assert page["can_view_logs"] or not page["logs"]["sources"]
    return {s["key"] for s in page["logs"]["sources"]}


@pytest.fixture
def two(world) -> Any:  # noqa: F811
    """One server with an Odoo service of client A and one of client B."""
    s: Any = Server()
    s.a = s.runtime("a.service", s.database(world.envs["A1-stg"]))
    s.b = s.runtime("b.service", s.database(world.envs["B1-stg"]))
    s.pg = Resource.objects.filter(kind="postgres_server").first()
    s.pg.identity = f"pg@h{s.agent.host_id}:5432"  # of the server itself, as a scan names it
    s.pg.save()
    return s


# ------------------------------------------------------------------------------- an Odoo service
def test_a_service_offers_its_own_log_and_no_other(two, people, fake):  # noqa: F811
    for who in ("admin", "a"):
        assert offered(people[who], two.a) == {A_LOG}
        assert codes(people[who], two.a, A_LOG) == {200}
        for other in ("odoo:b.service", "postgres", "proxy_access", "agent"):
            assert codes(people[who], two.a, other) == {404}, other


def test_client_b_reads_nothing_on_client_a_s_service(two, people, fake):  # noqa: F811
    assert codes(people["b"], two.a, A_LOG) == {404}
    assert tab(people["b"], two.a) is None
    assert codes(people["fc"], two.a, A_LOG) == {404}  # a level that only sees part of a log
    assert not tab(people["fc"], two.a)["can_view_logs"]
    assert not fake.asked


def test_production_needs_the_higher_level(world, people, fake):  # noqa: F811
    s = Server()
    prod = s.runtime("a.service", s.database(world.envs["A1-prod"]))
    assert codes(people["a"], prod, A_LOG) == {404}
    assert not tab(people["a"], prod)["can_view_logs"]
    assert codes(people["admin"], prod, A_LOG) == {200}


@pytest.mark.parametrize("state", ["candidate", "rejected", "gone"])
def test_one_that_is_not_adopted_has_no_log(two, people, fake, state):  # noqa: F811
    Resource.objects.filter(pk=two.a.pk).update(state=state)
    for who in ("admin", "a"):
        assert codes(people[who], two.a, A_LOG) == {404}
        assert not tab(people[who], two.a)["can_view_logs"]
    assert not fake.asked


def test_one_that_serves_two_clients_is_for_administrators(world, people, fake):  # noqa: F811
    s = Server()
    both = s.runtime(
        "a.service", s.database(world.envs["A1-stg"]), s.database(world.envs["B1-stg"])
    )
    for who in ("a", "b"):
        assert codes(people[who], both, A_LOG) == {404}
        assert not tab(people[who], both)["can_view_logs"]
    assert codes(people["admin"], both, A_LOG) == {200}


def test_two_environments_need_the_right_over_both(world, people, fake):  # noqa: F811
    s = Server()
    both = s.runtime(
        "a.service", s.database(world.envs["A1-stg"]), s.database(world.envs["A1-prod"])
    )
    assert codes(people["a"], both, A_LOG) == {404}  # no right over production
    assert codes(people["admin"], both, A_LOG) == {200}


def test_one_that_moved_is_for_administrators_until_that_is_settled(two, people, fake):  # noqa: F811
    two.a.status = {"moved": {"config": "/etc/other.conf"}}
    two.a.attributes = {**two.a.attributes, "config": "/etc/a.conf"}
    two.a.save()
    assert codes(people["a"], two.a, A_LOG) == {404}
    assert codes(people["admin"], two.a, A_LOG) == {200}


def test_a_database_that_went_to_client_b_takes_the_log_along(world, people, fake):  # noqa: F811
    s = Server()
    database = s.database(world.envs["A1-stg"])
    service = s.runtime("a.service", database)
    assert codes(people["a"], service, A_LOG) == {200}
    Resource.objects.filter(pk=database.pk).update(environment=world.envs["B1-stg"])
    assert codes(people["a"], service, A_LOG) == {404}
    assert codes(people["b"], service, A_LOG) == {200}


def test_the_name_of_a_container_that_client_b_has_now_is_closed(world, people, fake):  # noqa: F811
    s = Server()
    mine = s.container("odoo", s.database(world.envs["A1-stg"]))
    assert codes(people["a"], mine, "container:odoo") == {200}
    s.container("odoo", s.database(world.envs["B1-stg"]), state="candidate")
    assert codes(people["a"], mine, "container:odoo") == {404}
    mine.status = {"container": "odoo", "containers": 2}
    mine.save()  # only the first one's name is known: nobody's log
    assert codes(people["admin"], mine, "container:odoo") == {404}


def test_a_cursor_of_one_service_opens_nothing_on_another(two, people, fake):  # noqa: F811
    read = {"subject": f"resource:{two.a.pk}", "source": A_LOG}
    api = api_as(people["admin"])
    cursor = api.post("/api/v1/monitoring/logs/", read, format="json").json()["cursor"]
    before = AuditEvent.objects.filter(action="monitoring.logs_viewed").count()
    other = {"subject": f"resource:{two.b.pk}", "source": "odoo:b.service", "cursor": cursor}
    assert api.post("/api/v1/monitoring/logs/", other, format="json").status_code == 200
    assert "cursor" not in fake.asked[-1][1]
    assert AuditEvent.objects.filter(action="monitoring.logs_viewed").count() == before + 1


def test_the_audit_names_the_service_and_the_client(two, people, world, fake):  # noqa: F811
    codes(people["a"], two.a, A_LOG)
    row = AuditEvent.objects.filter(action="monitoring.logs_viewed").latest("pk")
    assert (row.target_type, row.target_id) == ("discovery.resource", str(two.a.pk))
    assert row.client_id == world.a.pk
    assert row.detail["source"] == A_LOG and row.detail["host"] == two.a.host_id


# ---------------------------------------------------------------- PostgreSQL and the web proxy
def test_the_postgresql_log_stays_with_administrators(two, people, fake):  # noqa: F811
    pg = two.pg
    assert offered(people["admin"], pg) == {"postgres"}
    assert codes(people["admin"], pg, "postgres") == {200}
    assert codes(people["admin"], pg, A_LOG) == {404}
    assert codes(people["a"], pg, "postgres") == {404}


def test_a_postgresql_in_a_container_does_not_offer_the_log_of_the_server(two, people, fake):  # noqa: F811
    inside = Resource.objects.filter(kind="postgres_server").exclude(pk=two.pg.pk).get()
    assert not tab(people["admin"], inside)["can_view_logs"]
    assert codes(people["admin"], inside, "postgres") == {404}


def test_somebody_who_discovers_servers_is_no_administrator(two, people, fake):  # noqa: F811
    finder = make_user("finder")
    grant(finder, "developer")
    set_developer_level("all")
    pg = two.pg
    for resource, source in ((pg, "postgres"), (two.a, A_LOG)):
        ordinary = codes(finder, resource, source)
        page = tab(finder, resource)
        assert page is None or page["can_view_logs"] is (ordinary == {200})
    assert codes(finder, pg, "postgres") == {404}


def test_a_site_offers_the_log_of_its_own_proxy_only(two, people, fake):  # noqa: F811
    site = Resource.objects.filter(kind="route").first()
    caddy = two.res("route", "other", flavor="caddy")
    assert offered(people["admin"], site) == {"proxy_error", "proxy_access"}
    assert offered(people["admin"], caddy) == {"proxy"}
    assert codes(people["admin"], site, "proxy_access") == {200}
    assert codes(people["admin"], site, "proxy") == {404}
    for who in ("a", "b"):
        assert codes(people[who], site, "proxy_access") == {404}


@pytest.mark.parametrize("kind", ["database", "filestore"])
def test_a_database_and_a_filestore_have_no_log(two, people, fake, kind):  # noqa: F811
    resource = two.res(kind, "x", environment=None)
    page = tab(people["admin"], resource)
    assert page is not None and not page["can_view_logs"]
    assert codes(people["admin"], resource, "postgres") == {404}


# ------------------------------------------------------------------------------------ the server
def test_a_server_offers_the_log_of_its_agent_and_nothing_else(two, people, fake):  # noqa: F811
    subject = f"host:{two.agent.host_id}"
    page = api_as(people["admin"]).get(f"/api/v1/models/agents.host/{two.agent.host_id}").json()
    assert [s["key"] for s in page["logs"]["sources"]] == ["agent"]
    assert codes(people["admin"], two.a, "agent", subject) == {200}
    for source in (A_LOG, "postgres", "proxy_access", "proxy_error"):
        assert codes(people["admin"], two.a, source, subject) == {404}, source
    assert codes(people["a"], two.a, "agent", subject) == {404}


def test_every_page_has_the_tabs_of_its_own_things_and_a_place_for_notes(people):  # noqa: F811
    def tabs(model: str) -> list[str]:
        form = api_as(people["admin"]).get(f"/api/v1/views/{model}").json()["form"]
        assert "chatter" in {n["type"] for n in form["children"]}, model
        return [n["label"] for n in form["children"] if n["type"] == "tab"]

    assert tabs("agents.Host") == ["Health", "Incidents", "Operations", "Settings"]
    assert tabs("discovery.Resource") == ["Logs", "Operations", "Capabilities"]
    environment = ["Summary", "Health", "Logs", "Incidents", "Code", "Operations", "Settings"]
    assert tabs("tenancy.Environment") == environment
    assert "Operations" in tabs("tenancy.Project")


# -------------------------------------------------------------------------------- the environment
def environment_logs(person: Any, env: Any) -> Any:
    return api_as(person).get(f"/api/v1/models/tenancy.environment/{env.pk}").json()["logs"]


def test_an_environment_lists_its_own_odoo_and_leads_to_the_rest(two, people, world, fake):  # noqa: F811
    stg = world.envs["A1-stg"]
    logs = environment_logs(people["admin"], stg)
    assert [s["key"] for s in logs["sources"]] == [A_LOG]
    assert {link["label"] for link in logs["links"]} == {"PostgreSQL", "Web proxy"}
    for link in logs["links"]:
        pk = int(link["to"].partition("child=")[2].partition("#")[0])
        assert codes(people["admin"], Resource.objects.get(pk=pk), link["source"]) == {200}
    mine = environment_logs(people["a"], stg)
    assert [s["key"] for s in mine["sources"]] == [A_LOG] and mine["links"] == []


def test_who_cannot_open_the_proxy_s_page_keeps_its_log_on_the_environment(server, ago):  # noqa: F811
    """Only somebody who discovers servers opens the page of a site. A developer who may read the
    log of the web proxy, because every visitor in it is their client's, goes on reading it."""
    s = server()
    s.scan()
    ago(0)
    s.scan()
    assert s.open(*PATHS)
    logs = s.person.get(f"/api/v1/models/tenancy.environment/{s.env.pk}").json()["logs"]
    assert "proxy_access" in {x["key"] for x in logs["sources"]} and logs["links"] == []


def test_whoever_opens_servers_gets_a_link_only_to_a_log_they_may_read(two, world, fake):  # noqa: F811
    """Opening servers alone gives no link to a log that would then be refused."""
    engineer = make_user("engineer")
    grant(engineer, "developer", client=world.a)
    set_developer_level("all")
    logs = environment_logs(engineer, world.envs["A1-stg"])
    for link in logs["links"]:
        pk = int(link["to"].partition("child=")[2].partition("#")[0])
        assert codes(engineer, Resource.objects.get(pk=pk), link["source"]) == {200}


# ----------------------------------------------------------------- attacks from the security review
@pytest.mark.parametrize("site", ["refuses everybody", "removed 40 days ago"])
def test_a_proxy_without_a_visitor_of_theirs_is_closed(world, people, fake, site):  # noqa: F811
    """Nobody's site is no reason to ask nobody: a person needs the right over an environment
    whose visitors are in the log today."""
    s = Server()
    gone = (timezone.now() - timedelta(days=40)).isoformat()
    status = {
        "refuses everybody": {"serves_nobody": True},
        "removed 40 days ago": {"absent": gone, "visitors": [world.envs["B1-stg"].pk]},
    }[site]
    route = s.res("route", "only", flavor="nginx", status=status)
    levels = {"discover_hosts": "all", "view_inventory": "assigned"}
    role = Role.objects.create(key="no-logs", name="No logs")
    track(role, None)
    for capability, level in {**levels, "view_logs": "none"}.items():
        RoleCapability.objects.create(role=role, capability=capability, level=level)
    without, machine = make_user("without"), make_user("machine")
    User.objects.filter(pk=machine.pk).update(
        is_service_account=True, service_account_owner=people["admin"]
    )
    machine.refresh_from_db()
    set_developer_level("all")
    grant(without, "no-logs", client=world.a)
    grant(machine, "developer", client=world.a)
    for person in (without, machine, people["a"], people["b"]):
        page = tab(person, route)
        assert page is None or not page["can_view_logs"], person
        for source in ("proxy_access", "proxy_error"):
            assert codes(person, route, source) == {404}, person
        listed = f"/api/v1/monitoring/logs/sources/?subject=resource:{route.pk}"
        assert api_as(person).get(listed).status_code == 404, person
    assert not fake.asked
    assert offered(people["admin"], route) == {"proxy_error", "proxy_access"}


def test_client_b_reads_a_service_from_the_day_it_became_theirs(world, people, fake):  # noqa: F811
    """After an administrator gave A's database to B, its service's page leaves A's lines out as
    the environment's tab does, on every route; the PostgreSQL log stays with administrators."""
    s = Server()
    database = s.database(world.envs["A1-stg"])
    service = s.runtime("a.service", database)
    pg = s.res("postgres_server", "own")
    Resource.objects.filter(pk=pg.pk).update(identity=f"pg@h{s.agent.host_id}:5432")
    moved = timezone.now()
    change_resource(people["admin"], database.pk, "edit", {"environment": world.envs["B1-stg"].pk})

    def read(person: Any, subject: str) -> tuple[list[Any], list[bool]]:
        """From when each route asks the server, and whether its answer has A's old line."""
        fake.asked.clear()
        old = []
        for path in PATHS:
            url, body = log_read(path, service, A_LOG, subject=subject, at=1766397600000)
            r = api_as(person).post(url, body, format="json")
            assert r.status_code == 200, path
            old.append(MARKER.encode() in (r.getvalue() if r.streaming else r.content))
        return [request.get("since") for _, request, *_ in fake.asked], old

    since, old = read(people["b"], f"resource:{service.pk}")
    assert max(s or 0 for s in since) >= int(moved.timestamp()) and old == [False] * len(PATHS)
    assert (since, old) == read(people["b"], f"environment:{world.envs['B1-stg'].pk}")
    assert read(people["admin"], f"resource:{service.pk}")[1] == [True] * len(PATHS)
    assert codes(people["a"], service, A_LOG) == {404}
    assert codes(people["b"], pg, "postgres") == {404}


# ------------------------------------------------------------------------- what the page says of it
def test_the_page_of_a_site_says_that_its_log_holds_every_site(two, people, fake):  # noqa: F811
    site = Resource.objects.get(kind="route")
    said = tab(people["admin"], site)["logs"]["notice"]
    assert "nginx" in said and two.agent.host.name in said and "all sites" in said
    assert "notice" not in tab(people["admin"], two.a)["logs"]


def test_the_page_of_a_site_names_no_server_to_whoever_may_not_open_it(world, people, fake):  # noqa: F811
    """Somebody who adopts databases for their client opens its site's page, but no server."""
    RoleCapability.objects.update_or_create(
        role=Role.objects.get(key="developer"),
        capability="adopt_inventory",
        defaults={"level": "assigned"},
    )
    s = Server()
    s.runtime("a.service", s.database(world.envs["A1-stg"]))
    page = tab(people["a"], Resource.objects.get(kind="route"))
    assert page["can_view_logs"] and "all sites" in page["logs"]["notice"]
    assert s.agent.host.name not in str(page)


def test_capabilities_and_the_logs_tab_say_the_same(two, people, fake):  # noqa: F811
    """What has a Logs tab does not stand there as missing, and no name of a plan is shown."""
    seen = set()
    for resource in Resource.objects.filter(host=two.agent.host_id, state="adopted"):
        page = tab(people["admin"], resource)
        logs = page["capabilities"]["logs"]
        assert (logs["state"] == "enabled") is page["can_view_logs"], (resource.kind, logs)
        seen.add((resource.kind, page["can_view_logs"]))
        for name, item in page["capabilities"].items():
            assert not re.search(r"M[0-9]|_", item["reason"]), (name, item["reason"])
    assert {("runtime", True), ("route", True), ("postgres_server", True),
            ("postgres_server", False), ("database", False)} <= seen  # fmt: skip


def test_an_environment_names_its_server_to_whoever_may_open_it(two, people, world):  # noqa: F811
    """The values of the server are not those of the environment alone; and no link leads to a
    page that is closed."""
    host = two.agent.host
    at = f"/api/v1/models/tenancy.environment/{world.envs['A1-stg'].pk}"
    admin, developer = (api_as(people[who]).get(at).json() for who in ("admin", "a"))
    assert admin["health"]["server"] == {"name": host.name, "href": f"/hosts/{host.pk}"}
    assert developer["health"]["server"] is None
    assert {r["host"] for r in admin["sharing_resources"]} == {host.pk}
    assert developer["sharing_resources"]
    assert not any("host" in r for r in developer["sharing_resources"])
