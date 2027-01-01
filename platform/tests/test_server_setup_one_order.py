"""One order for each task: an agent that asks again for the secrets of a set-up gets the same
order, so it cannot fetch a newer one after root removed something by hand."""

from typing import Any

import pytest

from tests.test_server_setup import order_of, running_apply, world  # noqa: F401  (a fixture)

pytestmark = pytest.mark.django_db


def test_a_second_request_of_one_task_gets_the_same_order(world: Any) -> None:  # noqa: F811
    _, task = running_apply(world)
    first, order = order_of(task)
    again, later = order_of(task)
    assert later["number"] == order["number"] and later["expires_at"] == order["expires_at"]
    assert again == first
