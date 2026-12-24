# ruff: noqa: F811
"""Whose service it is: what a scan sees beside the name and the database of an Odoo service. Every
case goes through a real scan, the real adoption actions and the operations API."""

from typing import Any

import pytest
from temporalio.exceptions import ApplicationError

from base.accounts.models import Role, RoleCapability
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.operations_helpers import env_target
from discovery.models import DriftProposal, Resource
from fleet.agents import steps, tasks
from fleet.agents.models import AgentTask
from fleet.operations.models import Operation, ResourceLease
from monitoring.tests.test_logs_known_server import Scanned, client, container, unit
from monitoring.tests.test_logs_security import KEYS, sources_url
from tests.test_service_control_certain import ask, planned, refused
from tests.test_service_control_certain import people as people
from workflows import activities
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db


def log_sources(person: Any, env: Any) -> set[str]:
    return set(KEYS(api_as(person).get(sources_url(env))))


# --- the command line says which database, not the configuration file -------------------------


def two_with_options(people: Any, env: Any, kind: str, options: list[str]) -> Scanned:
    """Two Odoo services whose files say the same; the second is started with `options`."""
    server, names = Scanned(people), ("a-odoo-1", "b-odoo-1")
    containers, units, host = [], [unit(n) for n in names], "localhost"
    if kind == "compose":
        containers, units, host = client("a") + client("b"), [], "10.0.0.5"
        next(c for c in containers if c["name"] == "b-odoo-1")["command"] = {
            "option_names": options
        }
    else:
        units[1]["process"]["option_names"] = options
    server.scan(containers, {n: (host, "odoo") for n in names}, units)
    server.adopt({"a-odoo-1": env, "a-odoo-1.service": env})
    server.scan(containers, {n: (host, "odoo") for n in names}, units)
    return server


@pytest.mark.parametrize(
    ("kind", "option"),
    [("systemd", o) for o in ("d", "r", "db_user", "db_host", "db_port", "db_h", "D", "data-dir")]
    + [("compose", "database"), ("systemd", "db-filter"), ("compose", "db-filter")],
)
def test_a_service_whose_command_line_names_its_database_is_uncertain(world, people, kind, option):
    env = world.envs["A1-stg"]
    two_with_options(people, env, kind, ["workers", option])
    for who in ("dev", "admin"):
        assert "b-odoo" not in refused(ask(people[who], env_target(env)), "for certain")
    assert log_sources(people["dev"], env) == set()
    assert not DriftProposal.objects.exists()


@pytest.mark.parametrize("kind", ["systemd", "compose"])
def test_other_options_on_the_command_line_change_nothing(world, people, kind):
    env = world.envs["A1-stg"]
    options = ["http-port", "workers", "u", "i", "db_maxconn", "logfile", "no-http"]
    two_with_options(people, env, kind, options)
    assert len(planned(ask(people["dev"], env_target(env)))) == 2  # both serve A's database


def test_a_stopped_unit_keeps_what_its_command_line_said(world, people):
    env = world.envs["A1-stg"]
    server = two_with_options(people, env, "systemd", ["d"])
    off = {"unit": "b-odoo-1.service", "status": "ok", "active_state": "inactive"}
    hosts = {"a-odoo-1": ("localhost", "odoo")}
    for _ in range(2):
        server.scan([], hosts, [unit("a-odoo-1"), off])
    assert Resource.objects.get(name="b-odoo-1.service").status["active_state"] == "inactive"
    refused(ask(people["dev"], env_target(env), "start"), "for certain")


@pytest.mark.parametrize(
    ("command", "known"),
    [
        ({"config_path": "/other.conf"}, False),  # odoo -c /other.conf
        ({"config_path": "odoo -d b"}, False),  # sh -c "odoo -d b", from an agent of before
        ({"option_names": ["config"]}, False),  # the same from this one: it sends no command
        ({"config_path": "/etc/odoo/odoo.conf"}, True),  # odoo -c <the mounted file>
        ({"option_names": []}, True),
    ],
)
def test_a_container_counts_by_its_mounted_file_only_when_its_command_uses_it(
    world, people, command, known
):
    env, server = world.envs["A1-stg"], Scanned(people)
    containers = client("a")
    hosts = {"a-odoo-1": ("db", "odoo")}
    containers[0]["command"] = command
    server.scan(containers, hosts)
    server.adopt({"a-odoo-1": env})
    for _ in range(2):
        asked = ask(people["dev"], env_target(env), "restart")
        if known:
            assert planned(asked)[0]["container"] == "a-odoo-1"
        else:
            refused(asked, "for certain", "administrator")
        assert bool(log_sources(people["dev"], env)) is known
        server.scan(containers, hosts)


# --- a service that is gone used the same database ---------------------------------------------


class Replaced:
    """Client A's service is gone from the server and another service uses the same database host
    and name. The database is still assigned to A."""

    def __init__(self, world: Any, people: Any, kind: str = "compose") -> None:
        self.a, self.b, self.people, self.kind = (
            world.envs["A1-stg"], world.envs["B1-stg"], people, kind,
        )  # fmt: skip
        self.server = Scanned(people)
        self.see("a")
        self.server.adopt({"a-odoo-1": self.a, "a-odoo-1.service": self.a})
        self.see("b")
        self.server.adopt({})

    def see(self, *who: str) -> None:
        names, host = [f"{w}-odoo-1" for w in who], "172.28.0.5"
        containers = [c for w in who for c in client(w)] if self.kind == "compose" else []
        units = [] if self.kind == "compose" else [unit(n) for n in names]
        self.server.scan(containers, {n: (host, "odoo") for n in names}, units)

    def confirm_gone(self) -> None:
        change = DriftProposal.objects.get(resource__name__startswith="a", state="open")
        assert resolve(self.people["admin"], change, "accept") == 200
        assert Resource.objects.get(pk=change.resource_id).state == "gone"

    def assign(self, person: Any, env: Any) -> int:
        """Like the person who chooses the environment of the database on its page."""
        database = Resource.objects.get(kind="database")
        return act(person, database, "edit", environment=env.pk)


def act(person: Any, row: Resource, action: str, **body: Any) -> int:
    url = f"/api/v1/models/discovery.resource/{row.pk}/actions/{action}"
    return int(api_as(person).post(url, body, format="json").status_code)


def resolve(person: Any, change: DriftProposal, action: str) -> int:
    url = f"/api/v1/models/discovery.driftproposal/{change.pk}/actions/{action}"
    return int(api_as(person).post(url, {}, format="json").status_code)


@pytest.mark.parametrize("kind", ["compose", "systemd"])
@pytest.mark.parametrize("confirmed", [True, False])
def test_the_service_after_one_that_is_gone_is_not_the_first_clients(
    world, people, kind, confirmed
):
    now = Replaced(world, people, kind)
    if confirmed:
        now.confirm_gone()
        now.see("b")
    for who in ("dev", "ops", "admin"):
        for verb in ("stop", "start", "restart"):
            text = refused(ask(people[who], env_target(now.a), verb), "administrator")
            assert "b-odoo" not in text and "b/odoo" not in text
    assert not any("b-odoo" in key for key in log_sources(people["dev"], now.a))
    if confirmed:
        assert "assign" in text
        page = f"/api/v1/models/discovery.resource/{Resource.objects.get(name__startswith='b').pk}"
        restart = api_as(people["admin"]).get(page).json()["capabilities"]["restart"]
        assert "assign" in restart["reason"]


def test_an_administrator_says_whose_the_database_is_and_the_service_is_known_again(world, people):
    now = Replaced(world, people)
    now.confirm_gone()
    assert now.assign(people["admin"], now.a) == 200  # A's own new service: assigned once more
    for _ in range(2):
        assert planned(ask(people["dev"], env_target(now.a))) == [{"container": "b-odoo-1"}]
        now.see("b")


def test_the_database_given_to_the_other_client_is_theirs(world, people):
    now, bdev = Replaced(world, people), make_user("bdev")
    grant(bdev, "developer", client=world.b)
    now.confirm_gone()
    assert now.assign(people["admin"], now.b) == 200
    refused(ask(people["dev"], env_target(now.a)), "no adopted Odoo service")
    assert planned(ask(bdev, env_target(now.b))) == [{"container": "b-odoo-1"}]


@pytest.mark.parametrize("released", [False, True])
def test_a_clients_own_people_cannot_say_that_the_service_is_theirs(world, people, released):
    now = Replaced(world, people)
    now.confirm_gone()
    role = Role.objects.create(key="adopter", name="Adopter")
    for capability, level in (("adopt_inventory", "assigned"), ("view_inventory", "assigned"),
                              ("restart_service", "assigned_nonprod")):  # fmt: skip
        RoleCapability.objects.create(role=role, capability=capability, level=level)
    own = make_user("own")
    grant(own, "adopter", client=world.a)
    if released:
        assert act(people["admin"], Resource.objects.get(kind="database"), "unadopt") == 200
        act(own, Resource.objects.get(kind="database"), "accept", environment=now.a.pk)
    else:
        assert now.assign(own, now.a) == 200
    refused(ask(own, env_target(now.a)), "")


class Removed(Replaced):
    """The same, but A's unit was stopped first, so the scan does not see it vanish: systemd only
    stops listing it."""

    def __init__(self, world: Any, people: Any) -> None:
        self.a, self.b, self.people, self.kind = (
            world.envs["A1-stg"], world.envs["B1-stg"], people, "systemd",
        )  # fmt: skip
        self.server = Scanned(people)
        self.see("a")
        self.server.adopt({"a-odoo-1.service": self.a})
        off = {"unit": "a-odoo-1.service", "status": "ok", "active_state": "inactive"}
        self.server.scan([], {}, [off])


def test_the_service_after_a_unit_that_was_stopped_and_removed_is_not_the_first_clients(
    world, people
):
    now = Removed(world, people)
    now.see("b")
    now.server.adopt({})
    now.see("b")
    for who in ("dev", "ops", "admin"):
        for verb in ("stop", "start", "restart"):
            refused(ask(people[who], env_target(now.a), verb), "administrator", "assign")
    assert not any("b-odoo" in key for key in log_sources(people["dev"], now.a))
    assert now.assign(people["admin"], now.b) == 200
    bdev = make_user("bdev")
    grant(bdev, "developer", client=world.b)
    for _ in range(2):
        assert planned(ask(bdev, env_target(now.b))) == [{"unit": "b-odoo-1.service"}]
        now.see("b")


def test_a_stopped_unit_that_systemd_no_longer_lists_can_be_started_again(world, people):
    now = Removed(world, people)
    for _ in range(2):
        now.see()
        (step,) = planned(ask(people["dev"], env_target(now.a), "start"))
        assert step["unit"] == "a-odoo-1.service"
        assert now.assign(people["admin"], now.a) == 200  # nobody else uses it: nothing is lost
    now.see("a")
    assert planned(ask(people["dev"], env_target(now.a))) == [{"unit": "a-odoo-1.service"}]


def test_a_service_that_comes_back_makes_the_other_one_uncertain_again(world, people):
    now = Replaced(world, people)
    now.confirm_gone()
    assert now.assign(people["admin"], now.a) == 200
    now.see("a", "b")
    now.server.adopt({})
    now.see("b")
    refused(ask(people["dev"], env_target(now.a)), "administrator")


# --- the same names in another place ----------------------------------------------------------


class Renamed:
    """A service adopted from one configuration file and folder, and scans that find the same names
    (Compose project and service, or unit, and database) somewhere else."""

    def __init__(self, world: Any, people: Any, kind: str = "compose", folder: bool = True) -> None:
        self.env, self.people, self.kind = world.envs["A1-stg"], people, kind
        self.server, self.folder = Scanned(people), folder
        self.see("a")
        self.server.adopt({"odoo": self.env, "odoo.service": self.env})
        self.runtime = Resource.objects.get(kind="runtime")
        self.name = {"container": "odoo"} if kind == "compose" else {"unit": "odoo.service"}

    def see(self, place: str, config: str = "", state: str = "running", folder: str = "") -> None:
        path = config or place
        hosts = {path: ("db" if self.kind == "compose" else "localhost", "odoo")}
        if self.kind == "systemd":
            on = {**unit(path), "unit": "odoo.service", "active_state": "active", "main_pid": 7}
            off = {"unit": "odoo.service", "status": "ok", "active_state": "inactive"}
            return self.server.scan([], hosts if state == "running" else {},
                                    [on if state == "running" else off])  # fmt: skip
        odoo = container("odoo", "shop", "odoo")
        odoo["config"]["path_on_host"], odoo["state"] = f"/{path}.conf", state
        if self.folder:
            labels = {"com.docker.compose.project.working_dir": f"/srv/{folder or place}"}
            odoo["evidence"] = {"labels": labels}
        self.server.scan([odoo, container("shop-db-1", "shop", "db", image="postgres:17")], hosts)

    def change(self) -> DriftProposal:
        return DriftProposal.objects.get(resource=self.runtime, state="open")

    def refused(self, verb: str = "stop") -> None:
        for who in ("dev", "admin"):
            refused(ask(self.people[who], env_target(self.env), verb), "accept", "administrator")
        assert log_sources(self.people["dev"], self.env) == set()

    def controlled(self) -> None:
        assert planned(ask(self.people["dev"], env_target(self.env))) == [self.name]


KINDS = pytest.mark.parametrize("kind", ["compose", "systemd"])


@KINDS
def test_the_same_names_from_another_file_wait_until_the_change_is_accepted(world, people, kind):
    service = Renamed(world, people, kind)
    service.see("b")
    service.refused()
    page = f"/api/v1/models/discovery.resource/{service.runtime.pk}"
    shown = api_as(people["admin"]).get(page).json()["capabilities"]["restart"]
    assert "accept" in shown["reason"]
    host = {"type": "host", "id": service.runtime.host_id}
    asked = ask(people["admin"], host, "restart", **service.name)  # by name, with approval
    assert planned(asked) == [service.name] and asked.json()["state"] == "waiting_for_approval"
    assert resolve(people["admin"], service.change(), "accept") == 200
    service.controlled()
    service.see("b")
    service.controlled()


@KINDS
def test_a_change_that_was_rejected_stays_refused_until_the_first_place_is_back(
    world, people, kind
):
    service = Renamed(world, people, kind)
    service.see("b")
    assert resolve(people["admin"], service.change(), "reject") == 200
    service.see("b")
    service.refused()
    service.see("a")
    service.controlled()


@KINDS
def test_only_an_administrator_accepts_the_other_place(world, people, kind):
    service = Renamed(world, people, kind)
    service.see("b")
    role = Role.objects.create(key="adopter", name="Adopter")
    RoleCapability.objects.create(role=role, capability="adopt_inventory", level="assigned")
    grant(people["dev"], "adopter", client=world.a)
    for who in ("dev", "ops"):
        assert resolve(people[who], service.change(), "accept") in (403, 404)
        assert act(people[who], service.runtime, "unadopt") in (403, 404)
    service.refused()


@KINDS
def test_a_service_from_another_file_that_is_stopped_is_not_started(world, people, kind):
    service = Renamed(world, people, kind)
    if kind == "systemd":  # a stopped unit says nothing about its file: what was seen last holds
        service.see("b")
    for _ in range(2):
        service.see("b", state="exited")
    service.refused("start")
    assert resolve(people["admin"], service.change(), "accept") == 200
    service.controlled()


def test_the_same_file_from_another_compose_folder_waits_too(world, people):
    service = Renamed(world, people)
    service.see("b", config="a")
    assert set(service.change().changes) == {"folder"}
    service.refused()


def test_a_folder_that_was_not_known_at_adoption_is_not_a_change(world, people):
    service = Renamed(world, people, folder=False)
    Resource.objects.filter(pk=service.runtime.pk).update(
        attributes={k: v for k, v in Resource.objects.get(pk=service.runtime.pk).attributes.items()
                    if k != "folder"}
    )  # fmt: skip
    service.folder = True
    service.see("a")
    assert not DriftProposal.objects.exists()
    service.see("b", config="a")
    service.refused()


def test_a_folder_learned_later_leaves_the_service_controllable(world, people):
    service = Renamed(world, people, folder=False)
    service.folder = True
    service.see("a")
    service.see("a")
    service.controlled()


def test_a_service_that_moved_after_the_plan_is_not_touched(world, people):
    service = Renamed(world, people)
    operation = ask(people["dev"], env_target(service.env)).json()["id"]
    service.see("b")
    assert activities.begin_execution(operation, 0, 1) == ""
    with pytest.raises(ApplicationError, match="changed since the plan"):
        activities.run_action(operation)
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()


# --- a client alone on its server -------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "db_host"),
    [
        ("compose", "db"),
        ("compose", "172.17.0.1"),
        ("compose", "52.1.2.3"),
        ("systemd", "localhost"),
        ("systemd", "False"),  # no db_host in odoo.conf
        ("systemd", "/var/run/postgresql"),
        ("systemd", "pg.internal"),
    ],
)
def test_a_client_alone_on_its_server_is_served(world, people, kind, db_host):
    env, server, options = (
        world.envs["A1-stg"],
        Scanned(people),
        ["http-port", "workers", "logfile"],
    )
    if kind == "compose":
        containers, units = client("a"), []
        containers[0]["command"] = {"option_names": options}
        folder = {"com.docker.compose.project.working_dir": "/srv/a"}
        containers[0]["evidence"] = {"labels": folder}
        service = {"container": "a-odoo-1"}
    else:
        containers, units = [], [unit("a-odoo-1")]
        units[0]["process"]["option_names"] = options
        service = {"unit": "a-odoo-1.service"}
    for _ in range(2):
        server.scan(containers, {"a-odoo-1": (db_host, "odoo")}, units)
        server.adopt({"a-odoo-1": env, "a-odoo-1.service": env})
    step = {**service, "probe": f"e{env.pk}", "wait_seconds": 120}
    for who in ("admin", "ops", "dev"):
        asked = ask(people[who], env_target(env), "restart")
        assert planned(asked) == [step] and asked.json()["state"] == "queued", who
    operation = asked.json()["id"]
    assert activities.load_authority(operation, 0, 1) == ""
    assert activities.begin_execution(operation, 0, 1) == ""
    task = steps.ensure_task(
        Operation.objects.get(pk=operation), **(activities.run_action(operation) or {})
    )
    assert tasks.offer_next(task.agent)
    assert len(log_sources(people["dev"], env)) == 1
