# ruff: noqa: F811
"""A service is controlled from an environment only when the scans know for certain that it serves
that environment and no other. Every case goes through a real scan, the real Accept and the API."""

from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from temporalio.exceptions import ApplicationError

from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import env_target
from discovery.ingest import ingest
from discovery.models import Resource, Scan
from fleet.agents.models import AgentTask
from fleet.operations.models import Operation, PlanRevision, ResourceLease
from fleet.tests.agents_helpers import make_operation
from monitoring.tests.test_logs_known_server import PGVECTOR, Scanned, client, container, unit
from workflows import activities
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/operations.operation/"
S = Operation.State
VERBS = ["restart", "start", "stop"]


@pytest.fixture
def people(world):
    dev, ops = make_user("dev"), make_user("ops")
    grant(dev, "developer", client=world.a)
    grant(ops, "operations", client=world.a)
    return {"admin": make_admin(), "dev": dev, "ops": ops}


def ask(user: Any, target: dict[str, Any], verb: str = "stop", **arguments: str) -> Any:
    body = {"action_type": f"core.service.{verb}", "action_version": 1, "arguments": arguments,
            "targets": [target]}  # fmt: skip
    key = f"{user.pk}-{verb}-{target}-{Operation.objects.count()}"
    return api_as(user).post(URL, body, format="json", HTTP_IDEMPOTENCY_KEY=key)


def planned(response: Any) -> list[dict[str, Any]]:
    assert response.status_code == 202, response.content
    plan = PlanRevision.objects.get(operation=response.json()["id"])
    return [effect["args"] for effect in plan.content["effects"]]


def refused(response: Any, *words: str) -> str:
    """Refused with a reason a person understands, and nothing was planned, leased or issued."""
    text: str = response.content.decode()
    assert response.status_code == 400, text
    for word in words:
        assert word in text
    assert not Operation.objects.filter(action_type__startswith="core.service.").exists()
    assert not ResourceLease.objects.exists() and not AgentTask.objects.exists()
    return text


def two_containers(people: Any, envs: dict[str, Any], db_host: str, image: str) -> None:
    server = Scanned(people)
    server.scan(client("a", image) + client("b", image),
                {"a-odoo-1": (db_host, "odoo"), "b-odoo-1": (db_host, "odoo")})  # fmt: skip
    server.adopt(envs)


def two_servers(people: Any, envs: dict[str, Any], db_host: str, image: str) -> None:
    for who in ("a", "b"):
        server = Scanned(people)
        server.scan(client(who, image), {f"{who}-odoo-1": (db_host, "odoo")})
        server.adopt(envs)


def two_units(people: Any, envs: dict[str, Any], db_host: str, image: str) -> None:
    for who in ("a", "b"):
        server = Scanned(people)
        server.scan([], {f"{who}-odoo-1": (db_host, "odoo")}, [unit(f"{who}-odoo-1")])
        server.adopt({f"{name}.service": env for name, env in envs.items()})


UNCERTAIN = [
    (two_containers, "db", PGVECTOR),  # a database server the scan does not recognise
    (two_containers, "", "postgres:17"),  # no db_host in odoo.conf
    (two_servers, "db", PGVECTOR),
]


@pytest.mark.parametrize("who", ["dev", "ops", "admin"])
@pytest.mark.parametrize(("place", "db_host", "image"), UNCERTAIN)
def test_an_uncertain_service_is_not_controlled_from_an_environment(
    world, people, place, db_host, image, who
):
    env = world.envs["A1-stg"]
    place(people, {"a-odoo-1": env}, db_host, image)
    for verb in VERBS:
        text = refused(ask(people[who], env_target(env), verb), "for certain", "administrator")
        assert "b-odoo" not in text and "b/odoo" not in text


@pytest.mark.parametrize(
    ("place", "db_host"),
    [(two_servers, "10.0.0.5"), (two_units, "10.0.0.5"), (two_units, "/var/run/postgresql")],
)
def test_the_same_word_on_another_server_is_another_database(world, people, place, db_host):
    """Only the service of its own server is stopped; the other one belongs to nobody yet."""
    env = world.envs["A1-stg"]
    place(people, {"a-odoo-1": env}, db_host, "postgres:17")
    (step,) = planned(ask(people["admin"], env_target(env)))
    assert next(iter(step.values())).startswith("a-odoo-1")


@pytest.mark.parametrize("who", ["dev", "admin"])
def test_a_stop_of_staging_leaves_production_of_the_same_client_alone(world, people, who):
    staging, production = world.envs["A1-stg"], world.envs["A1-prod"]
    two_containers(people, {"a-odoo-1": staging, "b-odoo-1": production}, "db", "postgres:17")
    assert planned(ask(people[who], env_target(staging))) == [{"container": "a-odoo-1"}]


def test_staging_and_production_that_cannot_be_told_apart_are_both_refused(world, people):
    staging, production = world.envs["A1-stg"], world.envs["A1-prod"]
    two_containers(people, {"a-odoo-1": staging, "b-odoo-1": production}, "db", PGVECTOR)
    for who in ("dev", "admin"):
        refused(ask(people[who], env_target(staging)), "for certain")


def test_a_service_with_a_database_nobody_assigned_is_not_controlled(world, people):
    """The developer is told the reason, not that a permission is missing."""
    env = world.envs["A1-stg"]
    server = Scanned(people)
    server.scan([], {"odoo-a": ("localhost", "odoo")}, [unit("odoo-a")])
    server.adopt({"odoo-a.service": env})
    server.scan([], {"odoo-a": ("localhost", "odoo,other")}, [unit("odoo-a")])
    Resource.objects.filter(kind="database", name="other").update(environment=None)
    runtime = Resource.objects.get(kind="runtime")
    runtime.derived["isolation"] = "unknown"
    runtime.save()
    for who in ("dev", "admin"):
        refused(ask(people[who], env_target(env)), "for certain", "administrator")
    host = {"type": "host", "id": runtime.host_id}  # what the text points to does work
    asked = ask(people["admin"], host, "restart", unit="odoo-a.service")
    assert planned(asked) == [{"unit": "odoo-a.service"}]
    assert asked.json()["state"] == "waiting_for_approval"


def test_only_an_administrator_controls_an_uncertain_service_through_its_server(world, people):
    env = world.envs["A1-stg"]
    two_containers(people, {"a-odoo-1": env}, "db", PGVECTOR)
    server = {"type": "host", "id": Resource.objects.filter(kind="runtime")[0].host_id}
    for who in ("dev", "ops"):
        refused(ask(people[who], server, "restart", container="a-odoo-1"), "Unknown target")
    asked = ask(people["admin"], server, "restart", container="a-odoo-1")
    # no probe: the environment the record names may be another service's
    assert planned(asked) == [{"container": "a-odoo-1"}]
    assert asked.json()["state"] == "waiting_for_approval"


@pytest.mark.parametrize("db_host", ["db", "localhost"])
def test_a_client_alone_on_a_server_stops_and_starts_without_approval(world, people, db_host):
    """`db` is a Compose project, `localhost` a systemd unit; two scans see the service stopped."""
    env, server = world.envs["A1-stg"], Scanned(people)
    names, hosts = ("a-odoo-1", "odoo-a"), {"a-odoo-1": ("db", "odoo")}
    containers, units = client("a"), []
    if db_host == "localhost":
        containers, units, hosts = [], [unit("odoo-a")], {"odoo-a": ("localhost", "odoo")}
    server.scan(containers, hosts, units)
    server.adopt({"a-odoo-1": env, "odoo-a.service": env})
    service = {"unit": "odoo-a.service"} if units else {"container": names[0]}
    stop = ask(people["dev"], env_target(env), "stop")
    assert planned(stop) == [service] and stop.json()["state"] == "queued"
    if units:
        units, hosts = [{"unit": "odoo-a.service", "status": "ok", "active_state": "inactive"}], {}
    else:
        containers[0]["state"] = "exited"
    server.scan(containers, hosts, units)
    server.scan(containers, hosts, units)
    start = ask(people["dev"], env_target(env), "start")
    assert planned(start) == [{**service, "probe": f"e{env.pk}", "wait_seconds": 120}]
    assert start.json()["state"] == "queued"


def test_a_container_without_a_database_host_is_uncertain_even_alone(world, people):
    env, server = world.envs["A1-stg"], Scanned(people)
    server.scan(client("a"), {"a-odoo-1": ("", "odoo")})
    server.adopt({"a-odoo-1": env})
    refused(ask(people["dev"], env_target(env)), "for certain", "administrator")


def test_a_service_that_became_uncertain_after_the_plan_is_not_touched(world, people):
    env, server = world.envs["A1-stg"], Scanned(people)
    server.scan(client("a"), {"a-odoo-1": ("10.0.0.5", "odoo")})
    server.adopt({"a-odoo-1": env})
    operation = ask(people["dev"], env_target(env)).json()["id"]
    server.scan(client("a"), {"a-odoo-1": ("db.lan", "odoo")})
    assert activities.begin_execution(operation, 0, 1) == ""
    with pytest.raises(ApplicationError, match="changed since the plan"):
        activities.run_action(operation)
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()


def restart_of(person: Any, runtime: Resource) -> tuple[str, str]:
    page = api_as(person).get(f"/api/v1/models/discovery.resource/{runtime.pk}").json()
    shown = page["capabilities"]["restart"]
    return shown["state"], shown["reason"]


def test_the_page_says_why_a_service_cannot_be_controlled_and_who_can(world, people):
    two_containers(people, {"a-odoo-1": world.envs["A1-stg"]}, "db", PGVECTOR)
    state, reason = restart_of(people["admin"], Resource.objects.get(name="a/odoo"))
    assert state == "unknown" and "for certain" in reason and "administrator" in reason


def test_a_list_of_services_asks_nothing_for_each_row(world, people):
    api, url = api_as(people["admin"]), "/api/v1/models/discovery.resource/?kind=runtime"

    def queries() -> int:
        api.get(url)
        with CaptureQueriesContext(connection) as captured:
            assert api.get(url).status_code == 200
        return len(captured)

    two_containers(people, {"a-odoo-1": world.envs["A1-stg"]}, "db", PGVECTOR)
    few = queries()
    two_servers(people, {"a-odoo-1": world.envs["A1-stg"]}, "db", PGVECTOR)
    assert queries() == few


def test_the_page_of_a_service_that_can_be_controlled_is_as_before(world, people):
    server = Scanned(people)
    server.scan(client("a"), {"a-odoo-1": ("db", "odoo")})
    server.adopt({"a-odoo-1": world.envs["A1-stg"]})
    assert restart_of(people["admin"], Resource.objects.get(name="a/odoo"))[0] == "enabled"


# --- a container name says which service only while the scans find that service ----------------


class Named:
    """The service `a` of a staging environment, in a container with the plain name `odoo`."""

    def __init__(self, world: Any, people: Any) -> None:
        self.env, self.server = world.envs["A1-stg"], Scanned(people)
        self.see("a")
        self.server.adopt({"odoo": self.env})
        self.target = env_target(self.env)
        self.host = {"type": "host", "id": self.server.agent.host_id}

    def see(self, *projects: str) -> None:
        found = [container("odoo", p, "odoo") for p in projects]
        found += [container(f"{p}-db-1", p, "db", image="postgres:17") for p in projects]
        self.server.scan(found, {"odoo": ("db", "odoo")})


@pytest.mark.parametrize("adopted", [True, False])
def test_a_name_that_now_belongs_to_another_project_is_not_controlled(world, people, adopted):
    named = Named(world, people)
    named.see("b")
    if adopted:
        named.server.adopt({"odoo": world.envs["B1-stg"]})
        named.see("b")
    for who in ("dev", "admin"):
        text = refused(ask(people[who], named.target), "did not find this service")
        assert "b/odoo" not in text
    if not adopted:
        refused(ask(people["admin"], named.host, container="odoo"), "did not find this service")
    state, reason = restart_of(people["admin"], Resource.objects.get(name="a/odoo"))
    assert state == "unsupported" and "did not find this service" in reason
    if adopted:  # the service that has the name now is still controlled
        theirs = ask(people["admin"], env_target(world.envs["B1-stg"]))
        assert planned(theirs) == [{"container": "odoo"}]
        assert planned(ask(people["admin"], named.host, container="odoo")) == planned(theirs)


def test_a_service_that_was_removed_is_controlled_again_once_a_scan_finds_it(world, people):
    named = Named(world, people)
    named.see()
    refused(ask(people["dev"], named.target), "did not find this service")
    named.see("a")
    assert planned(ask(people["dev"], named.target)) == [{"container": "odoo"}]


def test_a_scan_that_could_not_ask_docker_says_nothing_about_the_service(world, people):
    named = Named(world, people)
    scan = Scan.objects.create(operation=make_operation(), host=named.server.agent.host)
    ingest(scan, {"discover.compose": {"probes": {"docker": {"status": "error"}}}})
    assert planned(ask(people["dev"], named.target)) == [{"container": "odoo"}]


def test_a_name_that_moved_after_the_plan_is_not_touched(world, people):
    named = Named(world, people)
    operation = ask(people["dev"], named.target).json()["id"]
    named.see("b")
    assert activities.begin_execution(operation, 0, 1) == ""
    with pytest.raises(ApplicationError, match="changed since the plan"):
        activities.run_action(operation)
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()
    assert Operation.objects.get(pk=operation).state == S.RUNNING
    assert activities.finish(operation, "failed", "changed") == "failed"
