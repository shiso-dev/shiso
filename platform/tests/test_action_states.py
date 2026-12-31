"""Which refused record actions of an extension a record carries: only those that say so."""

from typing import Any

import pytest

from base.tests.invitations_grants_helpers import api_as
from tests.test_server_setup import developer, world

pytestmark = pytest.mark.django_db
__all__ = ["world"]


def test_a_refused_action_that_keeps_its_reason_to_itself_is_left_out(world: Any) -> None:
    other = developer(world, discover_hosts="all")
    found = api_as(other).get(f"/api/v1/models/agents.host/{world.c.host.pk}").json()
    assert "allow_operations" not in found["actions"]
