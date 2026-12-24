"""A deactivated client's Delete does not name Deactivate, which its menu no longer has."""

import pytest

from base.tenancy.models import Client, Project

from .invitations_grants_helpers import api_as, make_admin

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("count,words", [(1, "1 project"), (2, "2 projects")])
def test_a_deactivated_client_says_only_what_stands_in_the_way(count, words):
    api = api_as(make_admin("inactive-delete-admin"))
    client = Client.objects.create(name="Gone client", slug="gone-client", is_active=False)
    for index in range(count):
        Project.objects.create(client=client, name=f"Project {index}")
    actions = api.get(f"/api/v1/models/tenancy.client/{client.pk}").json()["actions"]
    assert actions["delete"] == {"allowed": False, "reason": f"This client still has {words}."}
