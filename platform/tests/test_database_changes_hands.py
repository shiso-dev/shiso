# ruff: noqa: F811
"""A database that moves to another environment: an administrator says again whose the Odoo service
on it is, and a scan that runs at the same moment neither undoes the move nor blocks it for good."""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.models import Role
from base.tests.a5_harness import wait_until
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import env_target
from base.tests.u5c3a_helpers import ADOPT
from discovery import adoption, ingest
from discovery.models import Resource
from monitoring.tests.test_logs_known_server import Scanned
from tests.service_control_orders_helpers import ADDRESS, Server
from tests.test_service_control_certain import ask, planned, refused
from tests.test_service_control_certain import people as people
from tests.test_service_control_whose import act
from workflows.tests.service_control_helpers import one_connection as one_connection

db = pytest.mark.django_db
committed = pytest.mark.django_db(transaction=True)
KINDS = pytest.mark.parametrize("kind", ["compose", "systemd"])


def move(person: Any, database: Resource, env: Any) -> None:
    assert act(person, database, "edit", environment=env.pk) == 200


# --- whoever moves it ------------------------------------------------------------------------


@db
@KINDS
def test_a_clients_own_people_move_production_to_staging(world, people, kind):
    server = Server(world, people, kind)
    staging, production = server.env, world.envs["A1-prod"]
    move(people["admin"], server.database, production)
    move(people["dev"], server.database, staging)
    for who in ("dev", "admin"):
        refused(server.stop(who), "assign", "administrator")
    server.scan("a")
    refused(server.stop(), "assign")
    move(people["admin"], server.database, staging)
    server.controlled()


@db
@KINDS
def test_somebody_who_works_for_two_clients_moves_it_across(world, people, kind):
    server, theirs = Server(world, people, kind), world.envs["B1-stg"]
    both = make_user("both")
    grant(both, "developer", client=world.a)
    grant(both, "developer", client=world.b)
    move(both, server.database, theirs)
    for person in (both, people["admin"]):
        refused(ask(person, env_target(theirs)), "assign", "administrator")
    move(people["admin"], server.database, theirs)
    assert len(planned(ask(both, env_target(theirs)))) == 1


@db
def test_moved_and_moved_back_waits_too(world, people):
    server = Server(world, people, "systemd")
    move(people["dev"], server.database, world.envs["A2-stg"])
    move(people["dev"], server.database, server.env)
    refused(server.stop(), "assign", "administrator")


@db
def test_the_same_environment_once_more_is_no_move(world, people):
    server = Server(world, people, "systemd")
    move(people["dev"], server.database, server.env)
    server.controlled()


# --- a service that is rejected, or adopted together with its database ------------------------


@db
def test_a_rejected_service_that_goes_on_running_stays_its_clients(world, people):
    server = Server(world, people, "systemd")
    for event in ("released", "a", "assigned", "rejected", "a", "a"):
        server.happen(event)
        if event == "rejected":
            assert server.service.certain_environments() == {server.env.pk}
    assert server.service.state == "rejected"
    assert server.service.certain_environments() == {server.env.pk}
    server.happen("nothing")
    server.happen("a")
    assert server.service.certain_environments() == {None}
    server.happen("assigned")
    server.happen("a")
    assert server.service.certain_environments() == {server.env.pk}


@db
def test_a_database_and_a_service_found_after_it_are_adopted_together(world, people):
    server = Server(world, people, "systemd")
    server.scan("a + other name")
    later = Resource.objects.get(kind="runtime", name="next.service")
    assert later.pk > server.database.pk
    assert act(people["admin"], later, "reject") == 200
    server.scan("a")
    assert act(people["admin"], server.database, "unadopt") == 200
    body = {"resources": [server.database.pk, later.pk], "environment": server.env.pk}
    response = api_as(people["admin"]).post(ADOPT, body, format="json")
    assert response.status_code == 200, response.content
    server.scan("a + other name")
    server.controlled()


# --- at the same moment as a scan --------------------------------------------------------------


@pytest.fixture
def crowd(world):
    # an earlier test with real transactions removes the roles that the migrations made
    for key in ("administrator", "developer"):
        Role.objects.get_or_create(key=key, defaults={"name": key})
    return {"admin": make_admin(), "dev": make_user("dev")}


def somebody_waits() -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return bool(cursor.fetchone()[0])


def at_once(
    monkeypatch: Any, place: tuple[Any, str], first: Callable[[], Any], second: Callable[[], Any]
) -> None:
    """Two connections. `first` is held where it calls `place`; `second` then runs until it is done
    or waits for a row of `first`; then `first` goes on. Both have to finish."""
    module, name = place
    original, held, go = getattr(module, name), threading.Event(), threading.Event()
    problems: list[Exception] = []

    def hold(*args: Any, **kwargs: Any) -> Any:
        if threading.current_thread() is threads[0] and not held.is_set():
            held.set()
            assert go.wait(60)
        return original(*args, **kwargs)

    def run(work: Callable[[], Any]) -> None:
        try:
            work()
        except Exception as exc:
            problems.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(work,), daemon=True) for work in (first, second)]
    monkeypatch.setattr(module, name, hold)
    try:
        threads[0].start()
        assert held.wait(60), problems
        threads[1].start()
        wait_until(lambda: not threads[1].is_alive() or somebody_waits(), "the second one", 60)
    finally:
        go.set()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive()
    assert problems == []


@db
@pytest.mark.parametrize("args", [{"unit": "odoo.service"}, {"container": "odoo-odoo-1"}])
def test_what_a_controlled_service_writes_is_locked_in_the_same_order(world, people, args):
    server = Server(world, people, "systemd" if "unit" in args else "compose")
    with CaptureQueriesContext(connection) as queries:
        ingest.record_service_state(server.service.host_id, args, {"after": {"state": "active"}})
    (locks,) = [q["sql"] for q in queries if "FOR UPDATE" in q["sql"]]
    assert 'ORDER BY "discovery_resource"."id" ASC' in locks


@committed
def test_a_scan_does_not_undo_a_move_it_did_not_see(world, crowd, monkeypatch):
    server, theirs = Server(world, crowd, "systemd"), world.envs["B1-stg"]
    at_once(
        monkeypatch, (ingest, "_controlled_since"),  # it has read the rows and written nothing yet
        lambda: server.scan("a"),
        lambda: move(crowd["admin"], server.database, theirs),
    )  # fmt: skip
    assert server.database.environment_id == theirs.pk


@committed
def test_a_scan_that_misses_a_service_does_not_undo_its_release(world, crowd, monkeypatch):
    server = Server(world, crowd, "systemd")
    at_once(
        monkeypatch, (ingest, "_stopped"),  # it has read the service it did not find
        lambda: server.scan("nothing"),
        lambda: server.happen("released"),
    )  # fmt: skip
    assert server.service.state == "candidate" and server.service.status["released"] is True


@committed
def test_a_move_and_a_scan_that_starts_meanwhile_both_finish(world, crowd, monkeypatch):
    server, theirs = Server(world, crowd, "systemd"), world.envs["B1-stg"]
    at_once(
        monkeypatch, (adoption, "_confirm_services"),
        lambda: move(crowd["admin"], server.database, theirs),
        lambda: server.scan("a"),
    )  # fmt: skip
    assert server.database.environment_id == theirs.pk


@committed
def test_several_databases_adopted_at_once_and_a_scan_both_finish(world, crowd, monkeypatch):
    """The first database's service was found after the second one's."""
    scanned, env = Scanned(crowd), world.envs["A1-stg"]
    one, two = (Server._unit(n, n, True) for n in ("one", "two"))
    hosts = {"one": (ADDRESS, "one"), "two": (ADDRESS, "two")}
    scanned.scan([], {}, [Server._unit("two", "two", False)])
    scanned.scan([], {"one": hosts["one"]}, [one, Server._unit("two", "two", False)])
    scanned.scan([], hosts, [one, two])
    found = Resource.objects.order_by("pk")
    assert [r.name for r in found.filter(kind="runtime")] == ["two.service", "one.service"]
    assert [r.name for r in found.filter(kind="database")] == ["one", "two"]
    body = {
        "resources": [r.pk for r in found.filter(kind="database")],
        "environment": env.pk,
        "acknowledge": True,
    }

    def adopt() -> None:
        response = api_as(crowd["admin"]).post(ADOPT, body, format="json")
        assert response.status_code == 200, response.content

    at_once(
        monkeypatch, (adoption, "_confirm_services"), adopt,
        lambda: scanned.scan([], hosts, [one, two]),
    )  # fmt: skip
    assert set(found.filter(kind="database").values_list("environment", flat=True)) == {env.pk}
