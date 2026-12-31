# ruff: noqa: F811
"""The systemd half of service_control_orders_helpers."""

import pytest

from base.tests.authority_helpers import world as world
from base.tests.operations_helpers import env_target
from discovery.models import Resource
from tests.service_control_orders_helpers import (
    ADDRESS,
    ORDERS,
    Server,
    away_service_does_not_go_to_the_next_client,
    whose_service_it_is_after,
)
from tests.test_service_control_certain import ask, planned, refused
from tests.test_service_control_certain import people as people
from tests.test_service_control_whose import act
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("kind", ["systemd"])
@pytest.mark.parametrize(("events", "first"), ORDERS, ids=[" > ".join(e) for e, _ in ORDERS])
def test_whose_service_it_is_after(world, people, kind, events, first):
    whose_service_it_is_after(world, people, kind, events, first)


@pytest.mark.parametrize("released", [False, True])
@pytest.mark.parametrize("kind", ["systemd"])
def test_a_service_that_was_away_does_not_come_back_as_the_next_clients(
    world, people, kind, released
):
    """The database was given to B while A's service was away."""
    away_service_does_not_go_to_the_next_client(world, people, kind, released)


def test_a_new_service_nobody_accepted_yet_leaves_the_first_one_controllable(world, people):
    server = Server(world, people, "systemd")
    server.scan("a + other name")
    assert planned(server.stop()) == [{"unit": "odoo.service"}]


def test_a_clients_own_people_do_not_get_the_service_of_a_database_nobody_assigned(world, people):
    """The database of a new service is assigned to nobody yet, and A's people take it."""
    server = Server(world, people, "systemd")
    names = {"a": (ADDRESS, "odoo"), "next": (ADDRESS, "theirs")}
    units = [Server._unit("odoo", "a", True), Server._unit("next", "next", True)]
    server.scanned.scan([], names, units)
    server.accept_services()
    theirs = Resource.objects.get(kind="database", name="theirs")
    assert act(people["dev"], theirs, "accept", environment=server.env.pk) == 200
    refused(server.stop(), "assign", "administrator")
    assert act(people["admin"], theirs, "edit", environment=server.env.pk) == 200
    assert len(planned(server.stop())) == 2


def test_a_service_that_turns_to_a_database_of_another_client_is_not_theirs(world, people):
    """A's service now names the database that is assigned to B."""
    server = Server(world, people, "systemd")
    b = world.envs["B1-stg"]
    names = {"a": (ADDRESS, "odoo"), "next": (ADDRESS, "theirs")}
    units = [Server._unit("odoo", "a", True), Server._unit("next", "next", True)]
    server.scanned.scan([], names, units)
    server.accept_services()
    theirs = Resource.objects.get(kind="database", name="theirs")
    assert act(people["admin"], theirs, "accept", environment=b.pk) == 200
    assert len(planned(ask(people["admin"], env_target(b)))) == 1
    server.scanned.scan([], {**names, "a": (ADDRESS, "theirs")}, units)
    assert server.service.certain_environments() == {None}
