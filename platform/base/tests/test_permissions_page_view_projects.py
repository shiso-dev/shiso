"""A person's permissions page shows the level that counts: without View projects on a line, the
permissions that open something to read count for nothing there, and the line says why."""

import pytest

from base.accounts.models import Grant, PersonCapability, Role

from .authority_helpers import world as world  # noqa: F401
from .invitations_grants_helpers import api_as, make_admin, make_user

pytestmark = pytest.mark.django_db

REASON = "Does not count without View projects."


@pytest.mark.parametrize(
    ("view", "level", "reason"), [("none", "none", REASON), (None, "assigned", None)]
)
def test_a_line_shows_the_level_that_counts(world, view, level, reason):
    user = make_user("dev")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    if view:
        PersonCapability.objects.create(user=user, capability="view_inventory", level=view)
    response = api_as(make_admin("boss")).get(f"/api/v1/models/accounts.user/{user.pk}")
    assert response.status_code == 200, response.content
    lines = {row["capability"]: row["lines"][0] for row in response.json()["permissions"]}
    adds = "none" if view else "all"
    for capability, expected in (("take_over_incidents", level), ("add_clients", adds)):
        assert lines[capability]["effective_level"] == expected, capability
    assert lines["take_over_incidents"].get("reason") == reason
    assert "reason" not in lines["receive_alerts"]
