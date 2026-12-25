"""A named environment that no longer exists leaves nothing waiting for ever, and the list of
operations asks no more of the database for 20 shared changes than for one."""

import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.tests.invitations_grants_helpers import api_as

from .shared_plan_helpers import URL, Shared, change, read

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    world.box = [change(world.prod, world.other)]
    return world


def post(user, operation, verb: str, body: dict[str, object]) -> int:
    url = f"{URL}{operation.pk}/actions/{verb}"
    key = uuid.uuid4().hex
    return api_as(user).post(url, body, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code


def test_a_named_environment_that_is_gone_takes_an_administrator_or_a_cancel(world):
    first, second = world.create(world.prod), world.create(world.prod)
    ann = world.person("ann", "operations", world.a, world.z)
    world.other.delete()
    assert read(ann, first)["actions"]["approve"]["allowed"] is False
    assert world.approve(ann, first).status_code == 403
    assert world.approve(world.boss, first).status_code == 200
    assert post(world.boss, second, "revise", {"arguments": {}}) == 200
    assert post(world.boss, second, "cancel", {"reason": "gone"}) == 200


def queries(user) -> tuple[int, int]:
    client = api_as(user)
    client.get(URL)  # what a first request loads once
    with CaptureQueriesContext(connection) as seen:
        response = client.get(URL)
    assert response.status_code == 200, response.content
    return len(response.json()["results"]), len(seen)


@pytest.mark.parametrize("who", ["administrator", "operations"])
def test_twenty_rows_cost_what_one_row_costs(world, who):
    user = world.boss
    if who != "administrator":
        user = world.person("ann", who, world.a, world.z)
    world.create(world.prod)
    one = queries(user)
    for _ in range(19):
        world.create(world.prod)
    twenty = queries(user)
    print(who, "rows, queries:", one, twenty)
    assert (one[0], twenty[0]) == (1, 20)
    assert twenty[1] == one[1]
