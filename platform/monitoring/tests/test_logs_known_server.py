# ruff: noqa: F811
"""The log of an Odoo service is offered to a client's people only when the scans know for certain
which databases it serves. Every case goes through a real scan and the real Accept action."""

from typing import Any

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as
from base.tests.test_service_accounts import make_sa
from discovery.ingest import ingest
from discovery.models import Relation, Resource, Scan
from fleet.tests.agents_helpers import make_agent, make_operation
from monitoring.logs import transport
from monitoring.logs.sources import PROXY_FILES
from monitoring.models import LogRequest
from monitoring.tests.test_logs import MARKER, fake, log_read, people  # noqa: F401
from monitoring.tests.test_logs_security import KEYS, sources_url

pytestmark = pytest.mark.django_db
AT = 1766397600000
ROUTES = ["/logs/", "context", "export"]
POSTGRES, PGVECTOR = "postgres:17", "pgvector/pgvector:pg17"


def container(name: str, project: str = "", service: str = "", *, image: str = "odoo:19",
              networks: list[str] | None = None) -> dict[str, Any]:  # fmt: skip
    """One container as the agent reports it; an Odoo reads `/<name>.conf`."""
    out: dict[str, Any] = {
        "name": name, "image": image, "state": "running", "project": project, "service": service,
        "inspected": True, "ports": [], "mounts": [], "evidence": {}, "env_secret_keys": {},
        "networks": [f"{project or 'bridge'}_default"] if networks is None else networks,
    }  # fmt: skip
    if image.startswith("odoo"):
        out["odoo"] = {"version": {"value": "19", "source": "image_name"},
                       "edition": {"value": "unknown", "source": ""}}  # fmt: skip
        out["config"] = {
            "path_in_container": "/etc/odoo/odoo.conf",
            "path_on_host": f"/{name}.conf",
        }
    return out


def client(name: str, image: str = POSTGRES, **kw: Any) -> list[dict[str, Any]]:
    """A Compose project with an Odoo and the PostgreSQL service `db`."""
    return [container(f"{name}-odoo-1", name, "odoo", **kw),
            container(f"{name}-db-1", name, "db", image=image)]  # fmt: skip


def unit(name: str) -> dict[str, Any]:
    return {"unit": f"{name}.service", "status": "ok", "process": {"config_path": f"/{name}.conf"}}


class Scanned:
    """A server the platform scans. `hosts` says for each Odoo its (db_host, database)."""

    def __init__(self, people: Any) -> None:
        self.agent, _ = make_agent()
        self.admin = api_as(people["admin"])

    def scan(
        self, containers: list[Any], hosts: dict[str, tuple[str, str]], units: Any = ()
    ) -> None:
        def listed(items: Any) -> dict[str, Any]:
            return {"items": list(items), "count": len(items), "truncated": False}

        configs = [
            {"path": f"/{name}.conf", "status": "ok", "fields": {"db_host": host, "db_name": db},
             "version": {}, "edition": {}, "secret_keys": {}, "addons": listed([]),
             "duplicates": listed([]), "filestores": listed([]),
             "database_candidates": listed([{"name": db, "sources": ["db_name"]}])}
            for name, (host, db) in hosts.items()
        ]  # fmt: skip
        outputs: dict[str, dict[str, Any]] = {
            "discover.compose": {"containers": listed(containers), "engine": "docker",
                                 "probes": {"docker": {"status": "ok"}}},
            "discover.systemd": {"units": listed(units), "probes": {"units": {"status": "ok"}}},
            "discover.odoo_files": {"configs": listed(configs), "probes": {}},
        }  # fmt: skip
        ingest(Scan.objects.create(operation=make_operation(), host=self.agent.host), outputs)

    def accept(self, row: Resource, **body: Any) -> None:
        url = f"/api/v1/models/discovery.resource/{row.pk}/actions/accept"
        assert self.admin.post(url, body, format="json").status_code == 200

    def adopt(self, envs: dict[str, Any]) -> None:
        """The services of this server by name, and each database whose Odoo is named in `envs`: one
        that two of them share goes to the first."""
        found = Resource.objects.filter(kind="runtime", host=self.agent.host)
        for runtime in found.order_by("identity"):
            if runtime.state != "adopted":
                self.accept(runtime)
            env = envs.get(runtime.status.get("container") or runtime.name)
            serves = Relation.objects.filter(kind="serves", source=runtime)
            for link in serves.select_related("target"):
                if env and link.target.state != "adopted":
                    self.accept(link.target, environment=env.pk)


def offered(person: Any, env: Any) -> set[str]:
    """What the list of sources offers; the environment's page must say the same, without the logs
    of the whole server for who reads them on the pages of their own."""
    api = api_as(person)
    listed = api.get(sources_url(env))
    keys = KEYS(listed) if listed.status_code == 200 else set()
    page = api.get(f"/api/v1/models/tenancy.environment/{env.pk}").json()
    listed_there = {s["key"] for s in page["logs"]["sources"]}
    elsewhere = keys & {"postgres", *(key for files in PROXY_FILES.values() for key, *_ in files)}
    assert listed_there == keys - (elsewhere if person.username == "logadmin" else set())
    return keys


def codes(person: Any, env: Any, source: str, **q: Any) -> list[int]:
    api = api_as(person)
    out = []
    for route in ROUTES:
        r = api.post(*log_read(route, env, source=source, at=AT, **q), format="json")
        assert (MARKER in r.content.decode()) == (r.status_code == 200), route
        out.append(r.status_code)
    return out


def nobody_but_administrators(world: Any, people: Any, fake: Any, *names: str) -> None:
    """No person of either client is offered or can read these logs, their own included."""
    asked = len(fake.asked)
    for who, env in (("a", world.envs["A1-stg"]), ("b", world.envs["B1-stg"])):
        assert offered(people[who], env) == set(), who
        for name in names:
            assert codes(people[who], env, name) == [404, 404, 404], (who, name)
    assert len(fake.asked) == asked, "the server was asked"


def one_place(world: Any, people: Any, host: str, image: str) -> Scanned:
    """Two clients' Compose projects whose Odoo names the same database host and database."""
    server = Scanned(people)
    server.scan(client("a", image) + client("b", image),
                {"a-odoo-1": (host, "odoo"), "b-odoo-1": (host, "odoo")})  # fmt: skip
    server.adopt({"a-odoo-1": world.envs["A1-stg"], "b-odoo-1": world.envs["B1-stg"]})
    return server


# ------------------------------------------------------------------- a host that names nothing
@pytest.mark.parametrize(
    ("host", "image"),
    [
        ("db", PGVECTOR),  # a name no known PostgreSQL service of the project has
        ("db.lan", PGVECTOR),
        ("host.docker.internal", POSTGRES),
        ("", POSTGRES),  # says nothing
        ("localhost", POSTGRES),
        ("127.0.0.1", POSTGRES),
        ("127.0.0.2", POSTGRES),
        ("::1", POSTGRES),
        ("::ffff:127.0.0.1", POSTGRES),
        ("0.0.0.0", POSTGRES),
        ("/var/run/postgresql", POSTGRES),
        ("10.0.0.1,10.0.0.2", POSTGRES),
    ],
)
def test_a_container_whose_database_server_is_not_known_is_for_administrators(
    world, people, fake, host, image
):
    server = one_place(world, people, host, image)
    names = ("container:a-odoo-1", "container:b-odoo-1")
    nobody_but_administrators(world, people, fake, *names)
    a = world.envs["A1-stg"]
    # each environment offers its own one: SHISO does not take the two for one database
    for env, own, other in ((a, *names), (world.envs["B1-stg"], *reversed(names))):
        assert offered(people["admin"], env) >= {own}
        assert other not in offered(people["admin"], env)
    assert codes(people["admin"], a, "container:a-odoo-1") == [200, 200, 200]
    on_server = f"/api/v1/monitoring/logs/sources/?subject=host:{server.agent.host_id}"
    assert KEYS(server.admin.get(on_server)) == {"agent"}


def test_plain_containers_that_name_a_database_server_are_for_administrators(world, people, fake):
    """A name alone does not say which server is meant, whatever is started later."""
    server = Scanned(people)
    a, b = container("a-odoo"), container("b-odoo")
    hosts = {"a-odoo": ("db", "odoo"), "b-odoo": ("db", "odoo")}
    server.scan([a], hosts)
    server.adopt({"a-odoo": world.envs["A1-stg"]})
    nobody_but_administrators(world, people, fake, "container:a-odoo")
    server.scan([b, a], hosts)  # b was started; nobody accepted anything
    nobody_but_administrators(world, people, fake, "container:a-odoo", "container:b-odoo")


def test_a_live_view_ends_when_the_database_server_is_no_longer_known(world, people, fake):
    env, server = world.envs["A1-stg"], Scanned(people)
    server.scan(client("a"), {"a-odoo-1": ("192.168.1.10", "odoo")})
    server.adopt({"a-odoo-1": env})
    api, read = api_as(people["a"]), {"source": "container:a-odoo-1"}
    first = api.post(*log_read("/logs/", env, **read), format="json")
    assert first.status_code == 200
    server.scan(client("a"), {"a-odoo-1": ("db.lan", "odoo")})
    asked = len(fake.asked)
    poll = log_read("/logs/", env, cursor=first.json()["cursor"], **read)
    assert api.post(*poll, format="json").status_code == 404
    assert len(fake.asked) == asked


# ------------------------------------------------------------------- a name that is a guess
@pytest.mark.parametrize("networks", [["a_default", "b_default"], []])
def test_a_database_server_found_by_its_name_alone_is_not_known(world, people, fake, networks):
    """Only a service of the container's own project is certainly the one its name means."""
    server = Scanned(people)
    server.scan(client("a", PGVECTOR, networks=networks) + client("b"),
                {"a-odoo-1": ("db", "odoo"), "b-odoo-1": ("db", "odoo")})  # fmt: skip
    server.adopt({"b-odoo-1": world.envs["B1-stg"]})
    b = world.envs["B1-stg"]
    assert "container:a-odoo-1" not in offered(people["b"], b)
    assert codes(people["b"], b, "container:a-odoo-1") == [404, 404, 404]
    assert not fake.asked


def test_one_database_record_of_a_service_and_a_container_is_nobodys(world, people, fake):
    """The name localhost is the server for a systemd service, and for a container it is itself."""
    server = Scanned(people)
    server.scan([container("b-odoo-1", "b", "odoo")],
                {"odoo-a": ("localhost", "odoo"), "b-odoo-1": ("localhost", "odoo")},
                [unit("odoo-a")])  # fmt: skip
    server.adopt({"b-odoo-1": world.envs["B1-stg"]})
    nobody_but_administrators(world, people, fake, "odoo:odoo-a.service", "container:b-odoo-1")


@pytest.mark.parametrize("host", ["192.168.1.10", "172.17.0.1", "/var/run/postgresql", "db"])
def test_a_private_address_or_a_name_on_two_servers_is_not_one_place(world, people, fake, host):
    """Each server has its own record: what one client gets says nothing about the other."""
    envs = {"a": world.envs["A1-stg"], "b": world.envs["B1-stg"]}
    for who in ("a", "b"):
        server = Scanned(people)
        server.scan([], {f"odoo-{who}": (host, "odoo")}, [unit(f"odoo-{who}")])
        assert offered(people["a"], envs["a"]) == ({"odoo:odoo-a.service"} if who == "b" else set())
        server.adopt({f"odoo-{who}.service": envs[who]})
    for who, other in (("a", "b"), ("b", "a")):
        assert offered(people[who], envs[who]) == {f"odoo:odoo-{who}.service"}
        assert codes(people[who], envs[who], f"odoo:odoo-{other}.service") == [404] * 3


# ------------------------------------------------------------------------------ what stays
def test_a_client_alone_on_a_docker_server_reads_its_log(world, people, fake):
    env, server = world.envs["A1-stg"], Scanned(people)
    server.scan(client("a"), {"a-odoo-1": ("db", "odoo")})
    server.adopt({"a-odoo-1": env})
    assert offered(people["a"], env) == {"container:a-odoo-1"}
    assert codes(people["a"], env, "container:a-odoo-1") == [200, 200, 200]


def test_two_clients_with_their_own_postgresql_each_read_their_own(world, people, fake):
    one_place(world, people, "db", POSTGRES)
    for who, env, other in (("a", "A1-stg", "b"), ("b", "B1-stg", "a")):
        assert offered(people[who], world.envs[env]) == {f"container:{who}-odoo-1"}
        assert codes(people[who], world.envs[env], f"container:{other}-odoo-1") == [404] * 3


@pytest.mark.parametrize("host", ["10.0.0.5", "fd00::5"])
def test_an_address_names_one_place_for_every_container_of_a_server(world, people, host):
    env, server = world.envs["A1-stg"], Scanned(people)
    server.scan(client("a", PGVECTOR), {"a-odoo-1": (host, "odoo")})
    server.adopt({"a-odoo-1": env})
    assert offered(people["a"], env) == {"container:a-odoo-1"}


@pytest.mark.parametrize("host", ["localhost", "", "/var/run/postgresql", "db.lan"])
def test_a_systemd_service_shares_the_names_of_its_server(world, people, host):
    env, server = world.envs["A1-stg"], Scanned(people)
    server.scan([], {"odoo-a": (host, "odoo")}, [unit("odoo-a")])
    server.adopt({"odoo-a.service": env})
    assert offered(people["a"], env) == {"odoo:odoo-a.service"}


def test_a_public_address_is_the_same_place_from_two_servers(world, people):
    env = world.envs["A1-stg"]
    for _ in range(2):
        server = Scanned(people)
        server.scan([], {"odoo-a": ("8.8.8.8", "odoo")}, [unit("odoo-a")])
        server.adopt({"odoo-a.service": env})
    assert offered(people["a"], env) == {"odoo:odoo-a.service"}


# --------------------------------------------------------------------------- waiting places
def test_one_person_leaves_a_waiting_place_of_every_server_free(world, people):
    """A service account counts for its owner, on one server and over all of them."""
    a, b = people["a"], people["b"]
    account, _, _ = make_sa(people["admin"], a, world.a)
    here, there = make_agent()[0], make_agent()[0]

    def waits(agent: Any, who: Any) -> bool:
        try:
            transport._admit(agent.pk, f"{LogRequest.objects.count():016x}", {}, who.pk)
        except transport.LogsUnavailable as exc:
            assert exc.reason == "busy"
            return False
        return True

    assert [waits(here, a), waits(here, account)] == [True, True]
    assert [waits(here, a), waits(here, account)] == [False, False]
    assert waits(here, b)  # the third place of this server
    assert [waits(there, account), waits(there, a)] == [True, False]  # three in all
