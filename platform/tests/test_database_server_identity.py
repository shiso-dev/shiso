# ruff: noqa: F811
"""Which PostgreSQL server an Odoo uses: what its command line, its variables and its file say,
resolved where the container resolves it. A wrong link shows one client's log to another and lets
him stop its service, so every case goes through a real scan and the real Accept action, and what
is not certain is not known."""

from typing import Any

import pytest

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as
from discovery.ingest import ingest
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.tests.agents_helpers import make_operation
from monitoring.logs import sources
from monitoring.tests.test_logs import people as people
from monitoring.tests.test_logs_known_server import PGVECTOR, Scanned, container, offered, unit

pytestmark = pytest.mark.django_db
A, B = "A1-stg", "B1-stg"


def at(network: str, address: str, *names: str) -> dict[str, Any]:
    """How a container stands in one network. The server's own end of it is `.1`."""
    where = f"{address}/16" if address else ""
    gateway = ".".join([*address.split(".")[:2], "0", "1"]) if address else ""
    return {"network": network, "names": list(names), "addresses": [where] if where else [],
            "gateways": [gateway] if gateway else []}  # fmt: skip


def placed(c: dict[str, Any], *endpoints: dict[str, Any], **database: Any) -> dict[str, Any]:
    """The container as an agent of today reports it."""
    out = {**c, "endpoints": list(endpoints), "networks": [e["network"] for e in endpoints]}
    if "odoo" in c:
        says = {"command": {}, "variables": {}, "script": True, "unclear": False, "own_names": []}
        out["command"] = {"option_names": [], "database": says | database}
    else:
        out["postgres"] = True
    return out


def project(name: str, net: str, *, image: str = PGVECTOR, **database: Any) -> list[dict[str, Any]]:
    """A Compose project: an Odoo at `.2`, its database service `db` at `.3`."""
    own = f"{name}_default"
    return [
        placed(container(f"{name}-odoo-1", name, "odoo"),
               at(own, f"{net}.0.2", f"{name}-odoo-1", "odoo"), **database),
        placed(container(f"{name}-db-1", name, "db", image=image),
               at(own, f"{net}.0.3", f"{name}-db-1", "db")),
    ]  # fmt: skip


def plain(name: str, address: str, network: str = "bridge", **kw: Any) -> dict[str, Any]:
    names = () if network == "bridge" else (name,)
    image = kw.pop("image", "odoo:19")
    return placed(container(name, image=image), at(network, address, *names), **kw)


def named(value: str | None) -> dict[str, Any]:
    return {"variables": {"HOST": value} if value is not None else {}}


class Server(Scanned):
    """`hosts` gives the file's `db_host`; None: the file does not have the line."""

    fields: dict[str, dict[str, Any]] = {}
    cut = False  # the agent had to leave containers out

    def scan(self, containers: Any, hosts: Any, units: Any = ()) -> None:
        def listed(items: Any) -> dict[str, Any]:
            return {"items": list(items), "count": len(items), "truncated": False}

        configs = []
        for name, (host, db) in hosts.items():
            fields = {"db_name": db} | ({} if host is None else {"db_host": host})
            fields |= self.fields.get(name, {})
            configs.append({
                "path": f"/{name}.conf", "status": "ok", "fields": fields, "version": {},
                "edition": {}, "secret_keys": {}, "addons": listed([]), "duplicates": listed([]),
                "filestores": listed([]),
                "database_candidates": listed([{"name": db, "sources": ["db_name"]}]),
            })  # fmt: skip
        ingest(Scan.objects.create(operation=make_operation(), host=self.agent.host), {
            "discover.compose": {"containers": listed(containers) | {"truncated": self.cut},
                                 "engine": "docker",
                                 "probes": {"docker": {"status": "ok"}}},
            "discover.systemd": {"units": listed(units), "probes": {"units": {"status": "ok"}}},
            "discover.odoo_files": {"configs": listed(configs), "probes": {}},
        })  # fmt: skip

    def row(self, name: str) -> Resource:
        rows = Resource.objects.filter(kind="runtime", host=self.agent.host)
        return next(r for r in rows if (r.status.get("container") or r.name) == name)

    def serves(self, name: str) -> set[int | None]:
        return self.row(name).certain_environments()

    def used(self, name: str) -> Relation:
        row = self.row(name)
        links = row.relations_out.filter(kind="uses_server", last_scan=row.last_scan)
        return links.select_related("target").get()

    def place(self, name: str) -> str:
        """Where its server is, without this server's own number."""
        return self.used(name).target.identity.replace(f"h{self.agent.host_id}", "h")

    def database(self, name: str) -> Resource:
        row = self.row(name)
        return row.relations_out.get(kind="serves", last_scan=row.last_scan).target


@pytest.fixture
def server(people) -> Server:
    return Server(people)


@pytest.fixture
def a(world) -> int:
    return int(world.envs[A].pk)


@pytest.fixture
def b(world) -> int:
    return int(world.envs[B].pk)


BOTH = {"a-odoo-1": (None, "odoo"), "b-odoo-1": (None, "odoo")}


def two(server: Server, world: Any, host: str | None = "db") -> None:
    server.scan(project("a", "172.18", **named(host)) + project("b", "172.19", **named(host)), BOTH)
    server.adopt({"a-odoo-1": world.envs[A], "b-odoo-1": world.envs[B]})


# ------------------------------------------------------------------- the doubt of an older record
def released_under_an_older_agent(server: Server, world: Any) -> None:
    """A's service and database are known by the word `db` alone; then A's service is released."""
    old = [container("a-odoo-1", "a", "odoo"), container("a-db-1", "a", "db", image=PGVECTOR)]
    server.scan(old, {"a-odoo-1": ("db", "odoo")})
    server.adopt({"a-odoo-1": world.envs[A]})
    url = f"/api/v1/models/discovery.resource/{server.row('a-odoo-1').pk}/actions/unadopt"
    assert server.admin.post(url, {}, format="json").status_code == 200


def test_a_better_identity_does_not_wash_the_doubt_off_a_released_service(server, world, people, a):
    released_under_an_older_agent(server, world)
    for _ in range(2):
        server.scan(project("a", "172.18"), {"a-odoo-1": ("db", "odoo")})
        assert None in server.serves("a-odoo-1")
    server.accept(server.row("a-odoo-1"))
    assert None in server.serves("a-odoo-1")
    assert offered(people["a"], world.envs[A]) == set()


def test_a_database_keeps_its_environment_when_its_server_gets_a_better_identity(server, world, a):
    old = [container("a-odoo-1", "a", "odoo"), container("a-db-1", "a", "db", image=PGVECTOR)]
    server.scan(old, {"a-odoo-1": ("db", "odoo")})
    server.adopt({"a-odoo-1": world.envs[A]})
    before = server.database("a-odoo-1")
    server.scan(project("a", "172.18"), {"a-odoo-1": ("db", "odoo")})
    after = server.database("a-odoo-1")
    assert (after.pk, after.state, after.environment_id) == (before.pk, "adopted", a)
    assert server.serves("a-odoo-1") == {a} and server.place("a-odoo-1") == "pg@h/a/db:5432"
    assert not DriftProposal.objects.filter(resource=after).exists()


def test_an_environment_is_not_carried_to_another_server(server, world, a):
    """The file names another server now: that is another database, whatever its name."""
    server.scan([], {"odoo-a": ("10.0.0.5", "odoo")}, [unit("odoo-a")])
    server.adopt({"odoo-a.service": world.envs[A]})
    assert server.serves("odoo-a.service") == {a}
    server.scan([], {"odoo-a": ("10.0.0.6", "odoo")}, [unit("odoo-a")])
    assert server.serves("odoo-a.service") == {None}


# --------------------------------------------------------- two clients, one word, one server
@pytest.mark.parametrize("in_file", [True, False])
def test_two_projects_with_the_host_db_each_have_their_own_database(
    server, world, people, a, b, in_file
):
    word = "db" if in_file else None
    server.scan(project("a", "172.18", **named("db")) + project("b", "172.19", **named("db")),
                {k: (word, "odoo") for k in BOTH})  # fmt: skip
    server.adopt({"a-odoo-1": world.envs[A], "b-odoo-1": world.envs[B]})
    assert (server.serves("a-odoo-1"), server.serves("b-odoo-1")) == ({a}, {b})
    assert offered(people["a"], world.envs[A]) == {"container:a-odoo-1"}
    assert offered(people["b"], world.envs[B]) == {"container:b-odoo-1"}


def test_the_word_db_of_two_plain_containers_never_is_one_record(server, world, people, a):
    """On Docker's own network no name is found; nothing says which server is meant."""
    first = plain("a-odoo", "172.17.0.2", **named("db"))
    hosts = {"a-odoo": (None, "odoo"), "b-odoo": (None, "odoo")}
    server.scan([first], {"a-odoo": hosts["a-odoo"]})
    server.adopt({"a-odoo": world.envs[A]})
    server.scan([first, plain("b-odoo", "172.17.0.3", **named("db"))], hosts)
    assert None in server.serves("a-odoo") and None in server.serves("b-odoo")
    assert server.database("a-odoo") != server.database("b-odoo")
    assert offered(people["a"], world.envs[A]) == set()


@pytest.mark.parametrize("host", ["10.0.0.5", "db.lan", "/var/run/postgresql"])
def test_one_word_on_two_servers_is_two_records(people, world, a, b, host):
    for who, env in (("a", A), ("b", B)):
        server = Server(people)
        server.scan([], {f"odoo-{who}": (host, "odoo")}, [unit(f"odoo-{who}")])
        server.adopt({f"odoo-{who}.service": world.envs[env]})
        assert server.serves(f"odoo-{who}.service") == {a if who == "a" else b}
    assert offered(people["a"], world.envs[A]) == {"odoo:odoo-a.service"}


# ------------------------------------------------------------- a client that names another one's
@pytest.mark.parametrize("word", ["a-db-1", "db.a_default", "172.18.0.3"])
def test_a_client_that_names_another_ones_database_does_not_get_there(
    server, world, people, a, word
):
    """Neither the name nor the address of A's container is reached from B's network."""
    two(server, world)
    theirs = project("b", "172.19", **named(word))
    server.scan(project("a", "172.18", **named("db")) + theirs, BOTH)
    assert None in server.serves("b-odoo-1")
    assert server.serves("a-odoo-1") == {a}
    assert server.database("b-odoo-1") != server.database("a-odoo-1")
    assert offered(people["a"], world.envs[A]) == {"container:a-odoo-1"}


def test_a_name_that_two_containers_answer_to_is_not_known(server, world):
    """B's database stands in A's network under the same alias, stopped or not."""
    for address in ("172.18.0.9", ""):
        theirs = project("b", "172.19", **named("db"))
        theirs[1]["endpoints"].append(at("a_default", address, "b-db-1", "db"))
        theirs[1]["networks"].append("a_default")
        server.scan(project("a", "172.18", **named("db")) + theirs, BOTH)
        assert server.used("a-odoo-1").basis == "unresolved"
        server.adopt({"a-odoo-1": world.envs[A]})
        assert None in server.serves("a-odoo-1")


def test_an_alias_in_two_networks_of_one_odoo_is_not_known(server):
    odoo, db = project("a", "172.18", **named("db"))
    odoo["endpoints"].append(at("shared", "172.20.0.2", "odoo"))
    odoo["networks"].append("shared")
    other = placed(container("x-db-1", "x", "db", image=PGVECTOR), at("shared", "172.20.0.3", "db"))
    server.scan([odoo, db, other], {"a-odoo-1": (None, "odoo")})
    assert server.used("a-odoo-1").basis == "unresolved"


def test_a_plain_container_with_the_alias_counts_too(server):
    """It is no Odoo and no PostgreSQL, but a name can lead to it."""
    pooler = placed(container("pooler", image="pgbouncer"), at("a_default", "172.18.0.7", "db"))
    server.scan([*project("a", "172.18", **named("db")), pooler], {"a-odoo-1": (None, "odoo")})
    assert server.used("a-odoo-1").basis == "unresolved"


@pytest.mark.parametrize("how", ["cut", "uninspected", "own hosts file"])
def test_a_name_is_not_known_when_somebody_else_may_answer(server, how):
    containers = project("a", "172.18", **named("db"))
    if how == "uninspected":
        blind = container("x", "x", "x", image="redis", networks=["a_default"])
        containers.append(blind)
    if how == "own hosts file":
        containers[0]["command"]["database"]["own_names"] = ["db"]
    server.cut = how == "cut"
    server.scan(containers, {"a-odoo-1": (None, "odoo")})
    assert server.used("a-odoo-1").basis == "unresolved"


def test_labels_that_name_another_ones_service_are_not_believed(server, world, people):
    """B's database container says it is `a`/`db`, with the same image as A's."""
    two(server, world)
    theirs = project("b", "172.19", **named("db"))
    theirs[1] |= {"project": "a", "service": "db"}
    server.scan(project("a", "172.18", **named("db")) + theirs, BOTH)
    assert None in server.serves("a-odoo-1") and None in server.serves("b-odoo-1")


@pytest.mark.parametrize("host", ["shop/db", "h1/a/db", "container:a-db-1", "db,db2", "x" * 512])
def test_a_host_that_is_no_host_makes_no_place(server, host):
    server.scan([], {"odoo-a": (host, "odoo")}, [unit("odoo-a")])
    assert server.used("odoo-a.service").basis == "unresolved"
    assert server.place("odoo-a.service").startswith("pg@h/in systemd:odoo-a.service/")


@pytest.mark.parametrize("word", ["db", "172.18.0.3"])
@pytest.mark.parametrize("says", [True, None, {}])
def test_an_agent_that_knows_the_names_but_cannot_send_them_makes_none_certain(server, says, word):
    """In a swarm, for one: then the labels alone do not count either, as for an older agent."""
    variables = named(word) if says else {}
    containers = project("a", "172.18", image="postgres:17", **variables)
    for c in containers:
        del c["endpoints"]
    if says == {}:  # nothing beside the file
        containers[0]["command"]["database"] = {}
    server.scan(containers, {"a-odoo-1": (word, "odoo")})
    assert server.used("a-odoo-1").basis == "unresolved"


# ------------------------------------------------------------------------------ over time
def test_an_address_from_before_the_update_of_the_agent_brings_no_environment_along(server, world):
    """The older agent did not say whose container has the address; by now it is B's."""
    host = {"a-odoo": ("172.17.0.3", "odoo")}
    server.scan([container("a-odoo")], host)
    server.adopt({"a-odoo": world.envs[A]})
    theirs = plain("b-db", "172.17.0.3", image=PGVECTOR)
    server.scan([plain("a-odoo", "172.17.0.2"), theirs], host)
    assert server.place("a-odoo") == "pg@h/container:b-db:5432"
    assert server.serves("a-odoo") == {None}


def test_one_private_address_on_two_servers_may_be_one_machine(people, world):
    """Nobody can tell, so neither is shown as a server of its own."""
    for env in (A, B):
        server = Server(people)
        server.scan([], {"odoo": ("10.0.0.5", "odoo")}, [unit("odoo")])
        server.adopt({"odoo.service": world.envs[env]})
    server.scan([], {"odoo": ("10.0.0.5", "odoo")}, [unit("odoo")])
    assert server.used("odoo.service").target.derived["isolation"] == "unknown"


def test_the_servers_own_end_of_a_docker_network_is_not_its_localhost(server, world, people, a, b):
    """A's service uses `localhost`; B publishes a PostgreSQL of his own at the server's address in
    his network."""
    theirs = project("b", "172.19", **named("172.19.0.1"))
    server.scan(theirs, {"odoo-a": ("localhost", "odoo"), "b-odoo-1": (None, "odoo")},
                [unit("odoo-a")])  # fmt: skip
    assert server.database("odoo-a.service") != server.database("b-odoo-1")
    server.adopt({"odoo-a.service": world.envs[A]})
    assert offered(people["a"], world.envs[A]) == {"odoo:odoo-a.service"}
    assert (server.serves("odoo-a.service"), server.serves("b-odoo-1")) == ({a}, {None})
    server.adopt({"b-odoo-1": world.envs[B]})
    assert server.serves("b-odoo-1") == {b}
    assert offered(people["a"], world.envs[A]) == {"odoo:odoo-a.service"}
    assert offered(people["b"], world.envs[B]) == {"container:b-odoo-1"}
    server.scan(theirs, {"odoo-a": ("localhost", "odoo"), "b-odoo-1": (None, "odoo")},
                [unit("odoo-a")])  # fmt: skip
    for name in ("odoo-a.service", "b-odoo-1"):  # it can also be one PostgreSQL after all
        assert server.used(name).target.derived["isolation"] == "unknown"


def test_an_older_agent_that_names_the_filter_option_makes_nothing_certain(server, world, a):
    """It sends the names of the options only; the agent of today sends the value beside them."""
    old = unit("odoo-a")
    old["process"]["option_names"] = ["db-filter"]
    server.scan([], {"odoo-a": ("localhost", "odoo")}, [old])
    server.adopt({"odoo-a.service": world.envs[A]})
    assert None in server.serves("odoo-a.service")
    old["process"]["database"] = says(False, command={"dbfilter": "^odoo$"})
    server.scan([], {"odoo-a": ("localhost", "odoo")}, [old])
    assert server.serves("odoo-a.service") == {a}


def test_an_address_handed_on_to_another_client_is_not_the_first_ones(server, world, people, a):
    """A's Odoo names its database by its address, which B's container has after a restart."""
    mine = project("a", "172.17", **named("172.17.0.3"))
    theirs = plain("b-db", "172.17.0.4", image=PGVECTOR)
    for c in (mine[0], mine[1]):
        c["endpoints"] = [{**e, "network": "bridge", "names": []} for e in c["endpoints"]]
        c["networks"] = ["bridge"]
    server.scan([*mine, theirs], {"a-odoo-1": (None, "odoo")})
    server.adopt({"a-odoo-1": world.envs[A]})
    assert server.serves("a-odoo-1") == {a}
    mine[1]["endpoints"] = [at("bridge", "")]
    server.scan([*mine, theirs], {"a-odoo-1": (None, "odoo")})
    assert None in server.serves("a-odoo-1")  # inside Docker's network, and nobody has it
    theirs["endpoints"] = [at("bridge", "172.17.0.3")]
    server.scan([*mine, theirs], {"a-odoo-1": (None, "odoo")})
    assert server.place("a-odoo-1") == "pg@h/container:b-db:5432"
    assert None in server.serves("a-odoo-1")
    assert offered(people["a"], world.envs[A]) == set()


def test_a_link_that_returns_after_another_database_is_not_confirmed(server, world, people, a, b):
    """One unit serves A's `odoo`, then B's `b`, then `odoo` again, now with B's data."""
    row = "odoo.service"
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({row: world.envs[A]})
    assert server.serves(row) == {a}
    server.scan([], {"odoo": ("localhost", "b")}, [unit("odoo")])
    server.adopt({row: world.envs[B]})
    assert server.serves(row) == {b}
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    assert None in server.serves(row)
    assert offered(people["a"], world.envs[A]) == set()


# --------------------------------------------------------------------- what the values say
def says(script: bool = True, **kw: Any) -> dict[str, Any]:
    return {"script": script, **kw}


HOST = "pg@h/a/db:5432"


@pytest.mark.parametrize(
    ("file", "database", "place"),
    [
        (None, says(), HOST),  # the script's own word is `db`
        (None, says(variables={"HOST": "a-db-1"}), HOST),
        (None, says(variables={"HOST": ""}), HOST),
        (None, says(variables={"DB_PORT_5432_TCP_ADDR": "db"}), HOST),
        (None, says(variables={"PGHOST": "db"}), HOST),
        (None, says(command={"db_host": "db"}), HOST),
        (None, says(False, command={"db_host": "db"}), HOST),
        (None, says(False, variables={"PGHOST": "db"}), HOST),
        ("db", says(variables={"HOST": "other"}), HOST),  # the line in the file wins
        ("other", says(command={"db_host": "db"}), HOST),
        (None, says(variables={"HOST": "db", "PORT": "5433"}), "pg@h/a/db:5433"),
        ("db", says(command={"db_port": "5433"}) | {"file_port": "5432"}, "pg@h/a/db:5433"),
        # without a line in the file the script adds its own word after the command's, where it wins
        ("db", says(command={"db_port": "5433"}), HOST),
        (None, says(command={"db_host": "other"}), HOST),
        # what depends on the version of Odoo, or what nobody can tell
        (None, says(command={"db_host": "other"}, variables={"PGHOST": "db"}), None),
        (None, says(variables={"HOST": "db", "PGHOST": "other"}), None),
        ("db", says(variables={"PGHOST": "other"}), None),
        ("db", says(variables={"PGPORT": "5433"}, command={}) | {"file_port": "5432"}, None),
        ("False", says(variables={"HOST": "db"}), None),
        ("db", says(unclear=True), None),
        (None, says(False, variables={}), None),
    ],
)  # fmt: skip
def test_the_value_that_counts(server, file, database, place):
    if port := database.pop("file_port", None):
        server.fields = {"a-odoo-1": {"db_port": port}}
    server.scan(project("a", "172.18", **database), {"a-odoo-1": (file, "odoo")})
    known = server.used("a-odoo-1").basis in ("compose_service", "container")
    assert (server.place("a-odoo-1") if known else None) == place


def test_the_database_of_the_command_line_is_the_one_served(server, world, a):
    server.scan(project("a", "172.18", command={"database": "live"}), {"a-odoo-1": (None, "odoo")})
    assert server.database("a-odoo-1").name == "live"
    server.adopt({"a-odoo-1": world.envs[A]})
    assert server.serves("a-odoo-1") == {a}
    server.scan(project("a", "172.18", variables={"PGDATABASE": "x"}), {"a-odoo-1": (None, "odoo")})
    assert None in server.serves("a-odoo-1")  # 17 and 18 do not read it


@pytest.mark.parametrize(
    ("where", "value", "known"),
    [
        ("file", "^odoo$", True), ("file", "False", True), ("file", "^odoo", False),
        ("file", "^(odoo|b)$", False), ("file", "^%d$", False), ("file", ".*", False),
        ("command", ".*", False), ("command", "^odoo$", True), ("variables", ".*", False),
    ],
)  # fmt: skip
def test_an_odoo_that_can_serve_more_databases_serves_unknown_environments(
    server, world, a, where, value, known
):
    database: dict[str, Any] = {}
    if where == "file":
        server.fields = {"a-odoo-1": {"dbfilter": value}}
    else:
        database = {where: {"ODOO_DBFILTER" if where == "variables" else "dbfilter": value}}
    server.scan(project("a", "172.18", **database), {"a-odoo-1": (None, "odoo")})
    server.adopt({"a-odoo-1": world.envs[A]})
    assert (None not in server.serves("a-odoo-1")) == known


def test_stopping_an_odoo_does_not_make_its_databases_certain(server, world):
    """A unit that does not run says nothing, and its links stay as they were seen last."""
    server.fields = {"odoo-a": {"dbfilter": ".*"}}
    server.scan([], {"odoo-a": ("localhost", "odoo")}, [unit("odoo-a") | {"main_pid": 7}])
    server.adopt({"odoo-a.service": world.envs[A]})
    server.scan([], {}, [{"unit": "odoo-a.service", "status": "ok", "active_state": "inactive",
                          "main_pid": 0}])  # fmt: skip
    assert None in server.serves("odoo-a.service")


# ------------------------------------------------------------------------------ must work
def test_an_odoo_and_its_database_in_two_projects_on_one_network(server, world, people, a):
    odoo = placed(container("a-odoo-1", "a", "odoo"), at("shared", "172.20.0.2", "odoo"),
                  **named("a-pg"))  # fmt: skip
    pg = placed(container("a-pg", "pg", "postgres", image=PGVECTOR),
                at("shared", "172.20.0.3", "a-pg"))  # fmt: skip
    server.scan([odoo, pg], {"a-odoo-1": (None, "odoo")})
    server.adopt({"a-odoo-1": world.envs[A]})
    assert server.serves("a-odoo-1") == {a}
    assert server.place("a-odoo-1") == "pg@h/pg/postgres:5432"
    assert offered(people["a"], world.envs[A]) == {"container:a-odoo-1"}


def test_two_plain_containers_on_a_network_of_their_own(server, world, a):
    pg = plain("pg", "172.21.0.3", "own", image=PGVECTOR)
    server.scan([plain("odoo", "172.21.0.2", "own", **named("pg")), pg], {"odoo": (None, "odoo")})
    server.adopt({"odoo": world.envs[A]})
    assert server.serves("odoo") == {a} and server.place("odoo") == "pg@h/container:pg:5432"
    record = Resource.objects.get(kind="postgres_server", host=server.agent.host)
    assert record.status["container"] == "pg"


def test_the_servers_own_end_of_a_docker_network_is_a_place_of_its_own(server, world, a):
    """PostgreSQL can listen there and at `localhost` with two different servers."""
    server.scan(project("a", "172.18", **named("172.18.0.1")), {"a-odoo-1": (None, "odoo")})
    server.adopt({"a-odoo-1": world.envs[A]})
    assert server.serves("a-odoo-1") == {a} and server.place("a-odoo-1") == "pg@h/172.18.0.1:5432"


@pytest.mark.parametrize("host", ["localhost", "", "/var/run/postgresql", "10.0.0.5"])
def test_a_systemd_service_with_a_socket_localhost_or_another_machine(server, world, a, host):
    server.scan([], {"odoo-a": (host, "odoo")}, [unit("odoo-a")])
    server.adopt({"odoo-a.service": world.envs[A]})
    assert server.serves("odoo-a.service") == {a}


# ------------------------------------------------------------------------- texts of a client
def test_a_zero_byte_or_a_long_text_does_not_end_the_scan(server):
    for name in ("odoo\x00", "odoo\ud800", "x" * 900):
        server.scan([], {"odoo-a": ("localhost", name), "odoo-b": ("localhost", "odoo")},
                    [unit("odoo-a"), unit("odoo-b")])  # fmt: skip
        assert server.database("odoo-a.service") != server.database("odoo-b.service")


# -------------------------------------------------------------------- the log after a handover
def test_the_next_client_reads_the_journal_from_the_day_it_is_his(server, world, people, a, b):
    def since(who: str, env: str) -> list[int]:
        one = {world.envs[env].pk}
        found = sources.for_subject(server.agent.host_id, world.envs[env].pk, lambda e: e <= one)
        assert all(s.until for s in found if s.since)
        return [s.since for s in found if s.kind == "journal"]

    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[A]})
    assert since("a", A) == [0]
    database = server.database("odoo.service")
    url = f"/api/v1/models/discovery.resource/{database.pk}/actions/edit"
    body = {"environment": world.envs[B].pk}
    assert server.admin.post(url, body, format="json").status_code == 200
    assert since("a", A) == [] and all(since("b", B)) and len(since("b", B)) == 1


def test_a_unit_that_was_another_clients_begins_anew_after_its_database_was_confirmed(
    server, world, people, a, b
):
    """A's service gets another name and the administrator assigns A's database again, as SHISO
    asks; then B gets the former name. What it wrote before is still A's."""
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[A]})
    database, usual = server.database("odoo.service"), server.row("odoo.service")
    url = f"/api/v1/models/discovery.resource/{database.pk}/actions/edit"
    for _ in range(2):  # twice: the second time there is a former link already
        server.scan([], {"odoo-a": ("localhost", "odoo")}, [unit("odoo-a")])
        server.adopt({"odoo-a.service": world.envs[A]})
        body = {"environment": world.envs[A].pk}
        assert server.admin.post(url, body, format="json").status_code == 200
        assert server.serves("odoo-a.service") == {a}  # the one that is gone casts no doubt
        assert offered(people["a"], world.envs[A]) == {"odoo:odoo-a.service"}
        server.scan([], {"odoo": ("localhost", "odoo"), "odoo-a": ("localhost", "odoo")},
                    [unit("odoo"), unit("odoo-a")])  # fmt: skip
        assert None in server.serves("odoo.service")  # back, and nobody has confirmed it
    server.scan([], {"odoo-a": ("localhost", "odoo")}, [unit("odoo-a")])
    assert server.admin.post(url, body, format="json").status_code == 200
    server.scan([], {"odoo": ("localhost", "b"), "odoo-a": ("localhost", "odoo")},
                [unit("odoo"), unit("odoo-a")])  # fmt: skip
    server.adopt({"odoo.service": world.envs[B]})
    one = {b}
    found = sources.for_subject(server.agent.host_id, b, lambda e: e <= one)
    assert [s.kind for s in found if s.kind == "journal"] == ["journal"]
    assert all(s.since and s.until for s in found if s.kind == "journal")
    assert server.serves("odoo.service") == {b} and server.serves("odoo-a.service") == {a}
    assert offered(people["a"], world.envs[A]) == {"odoo:odoo-a.service"}
    page = f"/api/v1/models/discovery.resource/{usual.pk}"
    assert api_as(people["a"]).get(page).status_code == 404
    assert api_as(people["b"]).get(page).status_code == 200


def journal(server: Server, environment: int) -> list[int]:
    found = sources.for_subject(server.agent.host_id, environment, lambda e: e <= {environment})
    return [s.since for s in found if s.kind == "journal"]


def test_a_service_first_seen_without_a_database_is_its_clients_from_the_assignment_on(
    server, world, a
):
    server.scan([], {}, [unit("odoo")])  # its configuration could not be read
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[A]})
    assert server.serves("odoo.service") == {a}
    assert len(journal(server, a)) == 1 and all(journal(server, a))


def test_a_second_database_of_a_known_service_hides_no_line(server, world, a):
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[A]})
    server.fields = {"odoo": {"db_name": "odoo,two"}}
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[A]})
    assert server.serves("odoo.service") == {a} and journal(server, a) == [0]


def test_a_service_that_an_administrator_gave_to_another_client_is_no_longer_the_formers(
    server, world, people, b
):
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[A]})
    page = f"/api/v1/models/discovery.resource/{server.row('odoo.service').pk}"
    assert api_as(people["a"]).get(page).status_code == 200
    server.scan([], {"odoo": ("localhost", "b")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[B]})
    assert server.serves("odoo.service") == {b} and all(journal(server, b))
    assert api_as(people["a"]).get(page).status_code == 404
    assert api_as(people["b"]).get(page).status_code == 200


def test_the_other_loopback_address_is_another_place_for_a_service_of_systemd(server, world, a, b):
    """Another PostgreSQL can listen there than at `localhost`."""
    server.scan([], {"odoo-a": ("localhost", "odoo"), "odoo-b": ("::1", "odoo")},
                [unit("odoo-a"), unit("odoo-b")])  # fmt: skip
    server.adopt({"odoo-a.service": world.envs[A], "odoo-b.service": world.envs[B]})
    assert server.place("odoo-a.service") == "pg@h:5432"
    assert server.place("odoo-b.service") == "pg@h/::1:5432"
    assert server.serves("odoo-a.service") == {a} and server.serves("odoo-b.service") == {b}
    for name in ("odoo-a.service", "odoo-b.service"):  # one server can listen at both
        assert server.used(name).target.derived["isolation"] == "unknown"


@pytest.mark.parametrize("kept", ["odoo", "postgres"])
def test_a_private_address_is_not_known_to_a_unit_when_no_container_says_its_own(server, kept):
    """In a swarm the address can be another container's tomorrow."""
    containers = [c for c in project("a", "172.18") if (kept == "odoo") == ("odoo" in c)]
    for c in containers:
        del c["endpoints"]
    for host, basis in (("172.18.0.3", "unresolved"), ("9.9.9.9", "literal")):
        server.scan(containers, {"odoo-a": (host, "odoo")}, [unit("odoo-a")])
        assert server.used("odoo-a.service").basis == basis
