# ruff: noqa: F811
"""The compose half of service_control_orders_helpers."""

import pytest

from base.tests.authority_helpers import world as world
from tests.service_control_orders_helpers import (
    ORDERS,
    away_service_does_not_go_to_the_next_client,
    whose_service_it_is_after,
)
from tests.test_service_control_certain import people as people
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("kind", ["compose"])
@pytest.mark.parametrize(("events", "first"), ORDERS, ids=[" > ".join(e) for e, _ in ORDERS])
def test_whose_service_it_is_after(world, people, kind, events, first):
    whose_service_it_is_after(world, people, kind, events, first)


@pytest.mark.parametrize("released", [False, True])
@pytest.mark.parametrize("kind", ["compose"])
def test_a_service_that_was_away_does_not_come_back_as_the_next_clients(
    world, people, kind, released
):
    """The database was given to B while A's service was away."""
    away_service_does_not_go_to_the_next_client(world, people, kind, released)
