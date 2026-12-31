"""Take over incidents also reads incidents, so like every such permission it counts only on a
line that views projects. Who receives alerts keeps what they see."""

import pytest

from base.accounts.models import PersonCapability
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as

from .test_take_over_incidents import LIST, person

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(("receives", "status"), [("none", 403), (None, 200)])
def test_without_view_projects_only_receiving_alerts_opens_incidents(world, receives, status):
    user = person("ops", "operations", client=world.a)
    PersonCapability.objects.create(user=user, capability="view_inventory", level="none")
    if receives:
        PersonCapability.objects.create(user=user, capability="receive_alerts", level=receives)
    api = api_as(user)
    assert api.get(LIST).status_code == status
    menu = api.get("/api/v1/navigation?version=2").content.decode()
    assert ('"/incidents"' in menu) is (status == 200)
