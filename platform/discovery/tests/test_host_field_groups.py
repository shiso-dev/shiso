"""Field-level `groups` (0163 point 14): the server's stored client fields are admin-only."""

import pytest

from base.accounts.models import RoleCapability
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db

URL = "/api/v1/models/agents.host/"


def test_an_administrator_gets_the_stored_client_fields_and_a_developer_does_not(world):
    host = make_host("grouped")
    seed_resource(host, "grouped-runtime", world.envs["A1-stg"])
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all"
    )
    admin_api, dev_api = api_as(make_admin("grouped-admin")), api_as(principal(world, "developer"))
    for url in (URL, f"{URL}{host.pk}"):
        admin = admin_api.get(url).json()
        admin = admin["results"][0] if "results" in admin else admin
        assert (admin["sole_client"], admin["client_count"]) == (world.a.pk, 1)
        dev = dev_api.get(url).json()
        dev = dev["results"][0] if "results" in dev else dev
        assert "sole_client" not in dev and "client_count" not in dev
        assert dev["client"] == world.a.pk and dev["client_name"] == world.a.name
