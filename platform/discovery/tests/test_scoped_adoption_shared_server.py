"""Q3-c: on a server whose environments belong to more than one client, the found items nobody
has linked yet show only to administrators and `discover_hosts:all` readers, not to an
`assigned` adopter of either client."""

import csv
import io
import json

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, Role, RoleCapability
from base.tests.discovery_ingest_helpers import outputs
from base.tests.invitations_grants_helpers import api_as, make_user
from discovery.models import Relation, Resource
from discovery.visibility import visible_relations
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host

from .discovery_adoption_helpers import Ctx, res, scan
from .discovery_adoption_helpers import c as c
from .test_scoped_adoption import adopter, listed

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/discovery.resource/?page_size=100"


def test_an_adopter_sees_unlinked_items_on_a_server_one_client_uses(c: Ctx):
    assert "acme_main" in listed(adopter(c))


def test_neither_clients_adopter_sees_unlinked_items_on_a_server_two_clients_share(c: Ctx):
    api_a = adopter(c)  # client A's environment uses debian
    other = make_user("scoped-b")
    Grant.objects.create(user=other, role=Role.objects.get(key="developer"), client=c.b)
    adopted = c.post(
        c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk}
    )
    assert adopted.status_code == 200, adopted.content  # client B now uses debian too
    assert "acme_main" not in listed(api_a)
    assert "acme_main" not in listed(api_as(other))
    one = f"/api/v1/models/discovery.resource/{res('database', 'acme_main').pk}"
    assert api_a.get(one).status_code == 404
    assert "acme_main" in listed(c.admin_api)


def test_a_runtime_on_a_shared_server_lists_no_unlinked_database_to_an_adopter(c: Ctx):
    api_a = adopter(c)
    adopted = c.post(
        c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk}
    )
    assert adopted.status_code == 200, adopted.content
    url = f"/api/v1/models/discovery.resource/{res('runtime', 'odoo19.service').pk}"
    seen = api_a.get(url).json()["derived"]
    assert "acme_main" not in seen["databases"] + seen["affected_scope"]
    assert "acme_main" not in {e["database"] for e in seen["scope"]}
    assert "acme_main" in c.admin_api.get(url).json()["derived"]["databases"]


def test_a_runtime_unlocks_unlinked_databases_by_its_own_server_not_by_name(c: Ctx):
    api_a = adopter(c)  # its own server (debian) holds an unlinked acme_main it may see
    shared = scan(make_host("shared"))  # a second server, same database names
    for name, env in (("acme_staging", c.env_a), ("beta_prod", c.env_b)):
        done = c.post(
            c.admin_api, shared.host.resources.get(kind="database", name=name), "accept",
            {"environment": env.pk},
        )  # fmt: skip
        assert done.status_code == 200, done.content  # both clients now use "shared"

    def scope(api: APIClient, host: Host) -> set[str]:
        runtime = host.resources.get(kind="runtime", name="odoo19.service")
        response = api.get(f"/api/v1/models/discovery.resource/{runtime.pk}")
        assert response.status_code == 200, response.content
        return {e["database"] for e in response.json()["derived"]["scope"]}

    assert "acme_main" not in scope(api_a, shared.host)
    assert "acme_main" in scope(c.admin_api, shared.host)
    assert "acme_main" in scope(api_a, c.scan_row.host)  # not over-hidden on its own server


def test_two_servers_sharing_one_remote_database_server_both_show_their_databases(c: Ctx):
    api_a = adopter(c)
    remote = json.loads(json.dumps(outputs("debian", "odoo_files-mirrored")))
    for output in remote.values():  # odoo19 now reaches a PostgreSQL on another machine
        for config in output.get("configs", {}).get("items", []):
            if config["fields"].get("db_user") == "odoo19":
                config["fields"]["db_host"] = "db.remote"
    first, second = (scan(make_host(n), remote) for n in ("x", "y"))
    for each in (first, second):  # a name is not known to be one machine for two servers
        done = c.post(
            c.admin_api, each.host.resources.get(kind="database", name="acme_staging"), "accept",
            {"environment": c.env_a.pk},
        )  # fmt: skip
        assert done.status_code == 200, done.content  # client A alone uses both x and y

    for host in (first.host, second.host):
        runtime = host.resources.get(kind="runtime", name="odoo19.service")
        response = api_a.get(f"/api/v1/models/discovery.resource/{runtime.pk}")
        assert response.status_code == 200, response.content
        assert "acme_main" in response.json()["derived"]["databases"], host.name


def test_a_scoped_list_asks_for_a_runtimes_derived_data_once(c: Ctx):
    api_a = adopter(c)
    api_a.get(LIST)  # warm the per-process caches
    with CaptureQueriesContext(connection) as captured:
        response = api_a.get(LIST)
    assert response.status_code == 200, response.content
    assert len(captured) <= 25, len(captured)  # 49 when each field asked again


REMOTE = {"acme_main", "acme_staging", "beta_prod"}  # on the PostgreSQL both servers reach
ENDPOINTS = (
    "/api/v1/models/discovery.resource/?page_size=100",
    "/api/v1/models/discovery.candidate/?page_size=100",
)
EXPORTS = ("/api/v1/exports/discovery.Resource", "/api/v1/exports/discovery.Candidate")


def names_in(api: APIClient, url: str) -> set[str]:
    response = api.get(url)
    assert response.status_code == 200, response.content
    return {row["name"] for row in response.json()["results"]}


def exported(api: APIClient, url: str) -> str:
    response = api.get(url)
    assert response.status_code == 200
    return b"".join(response.streaming_content).decode()  # type: ignore[attr-defined]


def two_clients_one_remote_database_server(
    c: Ctx, order: tuple[str, str], place: str = "db.remote"
):
    """Servers x (client A only) and z (client B only) both use the PostgreSQL on `place`. A public
    address is one place: the one row for each of its databases sits on whichever server scanned
    first. By a name each server has its own rows, which may be the same databases."""
    remote = json.loads(json.dumps(outputs("debian", "odoo_files-mirrored")))
    for output in remote.values():
        for config in output.get("configs", {}).get("items", []):
            if config["fields"].get("db_user") == "odoo19":
                config["fields"]["db_host"] = place
    hosts = {}
    for name in order:
        hosts[name] = scan(make_host(name), remote).host
    for name, env in (("x", c.env_a), ("z", c.env_b)):
        done = c.post(
            c.admin_api, hosts[name].resources.get(kind="database", name="acme_prod"), "accept",
            {"environment": env.pk},
        )  # fmt: skip
        assert done.status_code == 200, done.content
    return hosts


@pytest.mark.parametrize(("place", "rows"), [("db.remote", 6), ("9.9.9.9", 3)])
@pytest.mark.parametrize("order", [("x", "z"), ("z", "x")])
def test_one_remote_database_server_reached_by_two_clients_is_shared(c: Ctx, order, place, rows):
    hosts = two_clients_one_remote_database_server(c, order, place)
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="assigned"
    )
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="none"
    )  # adopters who run no scans
    envs = {"x": c.env_a, "z": c.env_b}
    apis = {}
    for name, client in (("x", c.a), ("z", c.b)):
        user = make_user(f"adopt-{name}")
        Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=client)
        apis[name] = api_as(user)
    remote = Resource.objects.filter(kind="database", identity__contains=place)
    assert {r.name for r in remote} == REMOTE and len(remote) == rows
    for name, other in (("x", "z"), ("z", "x")):
        api = apis[name]
        for url in ENDPOINTS:
            assert not REMOTE & names_in(api, url), (name, url)
        for url in EXPORTS:
            cells = {cell for row in csv.reader(io.StringIO(exported(api, url))) for cell in row}
            assert not REMOTE & cells, (name, url)
        for needle in REMOTE:
            for url in ENDPOINTS:
                found = api.get(f"{url}&search={needle}").json()["results"]
                assert needle not in {row["name"] for row in found}, (name, needle)
        for row in remote:
            one = f"/api/v1/models/discovery.resource/{row.pk}"
            assert api.get(one).status_code == 404, (name, row.name)
            adopted = c.post(api, row, "accept", {"environment": envs[name].pk})
            assert adopted.status_code in (403, 404), (name, row.name, adopted.status_code)
        own = hosts[name].resources.get(kind="runtime", name="odoo19.service")
        foreign = hosts[other].resources.get(kind="runtime", name="odoo19.service")
        own_url = f"/api/v1/models/discovery.resource/{own.pk}"
        assert api.get(own_url).status_code == 200
        assert not REMOTE & {e["database"] for e in api.get(own_url).json()["derived"]["scope"]}
        assert api.get(f"/api/v1/models/discovery.resource/{foreign.pk}").status_code == 404
    assert REMOTE <= names_in(c.admin_api, ENDPOINTS[0])
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all"
    )
    for name in apis:
        assert REMOTE <= names_in(apis[name], ENDPOINTS[0]), name


@pytest.mark.parametrize("order", [("w", "z"), ("z", "w")])
def test_a_remote_database_stays_with_the_client_whose_server_reaches_it_in_either_scan_order(
    c: Ctx, order
):
    """w is used by nobody, z by client B alone; both reach `db.remote`. Client B's adopter sees
    the databases as z reaches them, whichever scans first; those of w are for administrators."""
    api_a = adopter(c)  # before the remote scans: client A uses debian
    remote_out = json.loads(json.dumps(outputs("debian", "odoo_files-mirrored")))
    for output in remote_out.values():
        for config in output.get("configs", {}).get("items", []):
            if config["fields"].get("db_user") == "odoo19":
                config["fields"]["db_host"] = "db.remote"
    hosts = {name: scan(make_host(name), remote_out).host for name in order}
    done = c.post(
        c.admin_api, hosts["z"].resources.exclude(identity__contains="db.remote").get(
            kind="database", name="acme_prod"
        ), "accept",
        {"environment": c.env_b.pk},
    )  # fmt: skip
    assert done.status_code == 200, done.content
    user = make_user("adopt-z")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=c.b)
    api_b = api_as(user)
    rows = Resource.objects.filter(kind="database", identity__contains="db.remote")
    assert {r.name for r in rows} == REMOTE

    def ids(api: APIClient, url: str) -> set[int]:
        response = api.get(url)
        assert response.status_code == 200, response.content
        return {row["id"] for row in response.json()["results"]}

    wanted = {r.pk for r in rows if r.host_id == hosts["z"].pk}
    others = {r.pk for r in rows} - wanted
    assert {r.name for r in rows if r.pk in wanted} == REMOTE
    for url in ENDPOINTS:
        assert wanted <= ids(api_b, url) and not others & ids(api_b, url), url
        assert not (wanted | others) & ids(api_a, url), url
        assert wanted | others <= ids(c.admin_api, url), url
    runtime = hosts["z"].resources.get(kind="runtime", name="odoo19.service")
    seen = api_b.get(f"/api/v1/models/discovery.resource/{runtime.pk}").json()["derived"]
    assert REMOTE <= set(seen["databases"])
    assert wanted <= relation_ends(api_b)


@pytest.mark.parametrize("scans", [False, True])
def test_a_database_that_may_be_another_clients_waits_for_an_administrator(c: Ctx, scans):
    """Client B has `acme_main` on `db.remote` as z reaches it. Nobody can tell whether x means the
    same one, so client A's people get neither it nor its service or files, until an administrator
    says whose it is. Then each client has its own record."""
    hosts = two_clients_one_remote_database_server(c, ("x", "z"))
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="none" if scans else "assigned"
    )
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all" if scans else "none"
    )
    user = make_user("reads-x")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=c.a)
    api = api_as(user)

    def found(host: str) -> tuple[Resource, ...]:
        rows = hosts[host].resources
        return (
            rows.get(kind="database", name="acme_main"),
            rows.get(kind="runtime", name="odoo19.service"),
            rows.get(kind="filestore", name__endswith="/acme_main"),
        )

    def seen(rows: tuple[Resource, ...]) -> list[bool]:
        return [
            api.get(f"/api/v1/models/discovery.resource/{r.pk}").status_code == 200 for r in rows
        ]

    own, theirs = found("x"), found("z")
    assert own[0].pk != theirs[0].pk
    given = c.post(c.admin_api, theirs[0], "accept", {"environment": c.env_b.pk})
    assert given.status_code == 200, given.content
    assert seen(own) == seen(theirs) == [False, False, False]
    assert not {r.pk for r in own} & relation_ends(api)
    assert c.post(api, own[0], "accept", {"environment": c.env_a.pk}).status_code in (403, 404)
    given = c.post(c.admin_api, own[0], "accept", {"environment": c.env_a.pk})
    assert given.status_code == 200, given.content
    assert seen(own) == [True, True, True] and seen(theirs) == [False, False, False]
    theirs[0].refresh_from_db()
    assert theirs[0].environment_id == c.env_b.pk


def relation_ends(api: APIClient) -> set[int]:
    response = api.get("/api/v1/models/discovery.relation/?page_size=100")
    assert response.status_code == 200, response.content
    return {end for row in response.json()["results"] for end in (row["source"], row["target"])}


def test_a_relation_to_an_unlinked_database_on_a_shared_server_is_hidden_too(c: Ctx):
    api_a = adopter(c)
    adopted = c.post(
        c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk}
    )
    assert adopted.status_code == 200, adopted.content  # client B now uses debian too
    main = res("database", "acme_main").pk
    assert main not in relation_ends(api_a)
    assert main in relation_ends(c.admin_api)


def test_the_relation_rule_hides_a_remote_database_two_clients_reach(c: Ctx):
    two_clients_one_remote_database_server(c, ("x", "z"))
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="assigned"
    )
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="none"
    )
    user = make_user("adopt-x")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=c.a)
    remote = set(
        Resource.objects.filter(kind="database", identity__contains="db.remote").values_list(
            "pk", flat=True
        )
    )
    ctx = AuthorityContext.for_user(user, "adopt_inventory", frozenset({"assigned"}))
    ends = {end for r in visible_relations(ctx) for end in (r.source_id, r.target_id)}
    assert not remote & ends  # the rule itself: the API also checks both ends as resources
    assert remote <= relation_ends(c.admin_api)


def test_the_relation_rule_itself_hides_an_end_the_resource_rule_hides(c: Ctx):
    """The API also checks both ends against the resource rule, so only the rule shows it."""
    adopter(c)  # client A uses debian
    Resource.objects.create(  # client B uses it too, through something no relation reaches
        kind="filestore",
        name="b-files",
        identity="b-files",
        host=c.host,
        environment=c.env_b,
        first_seen=timezone.now(),
        last_seen=timezone.now(),
        first_scan=c.scan_row,
        last_scan=c.scan_row,
    )
    user = make_user("scoped-rule")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=c.a)
    ctx = AuthorityContext.for_user(user, "adopt_inventory", frozenset({"assigned"}))
    server = Relation.objects.get(
        source=res("database", "acme_staging"), kind="on_server"
    ).target_id
    ends = {end for r in visible_relations(ctx) for end in (r.source_id, r.target_id)}
    assert server not in ends and ends  # something else is still visible
