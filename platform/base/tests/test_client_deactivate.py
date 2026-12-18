"""A deactivated client is the archive of decision 0176 Q3: hidden from the list until the
Inactive filter asks, and no new project goes under it."""

import pytest
from rest_framework.test import APIClient

from base.audit.models import AuditEvent
from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import make_admin

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/tenancy.client/"


@pytest.fixture
def api():
    client = APIClient()
    client.default_format = "json"
    client.force_authenticate(make_admin("deactivator"))
    return client


def test_deactivate_hides_the_client_audits_it_and_blocks_new_projects(api):
    client = Client.objects.create(name="Old", slug="old")
    assert api.post(f"{URL}{client.pk}/actions/deactivate").status_code == 200
    assert (
        AuditEvent.objects.filter(action="client.deactivated", target_id=str(client.pk)).count()
        == 1
    )
    assert [r["id"] for r in api.get(URL).json()["results"]] == []
    asked = api.get(URL, {"filter": "inactive"}).json()["results"]
    assert [r["id"] for r in asked] == [client.pk]
    refused = api.post("/api/v1/models/tenancy.project/", {"client": client.pk, "name": "P"})
    assert refused.status_code == 400 and "inactive" in refused.content.decode()
    assert api.post(f"{URL}{client.pk}/actions/deactivate").status_code == 409
    assert api.post(f"{URL}{client.pk}/actions/reactivate").status_code == 200


def test_an_update_that_changes_nothing_writes_no_row(api):
    client = Client.objects.create(name="Same", slug="same")
    assert api.patch(f"{URL}{client.pk}", {"name": "Same"}).status_code == 200
    assert not AuditEvent.objects.filter(action="client.updated").exists()
    assert api.patch(f"{URL}{client.pk}", {"name": "Other"}).status_code == 200
    assert AuditEvent.objects.filter(action="client.updated").count() == 1


def test_the_is_active_parameter_asks_for_inactive_clients_too(api):
    client = Client.objects.create(name="Old2", slug="old2", is_active=False)
    assert [r["id"] for r in api.get(URL, {"is_active": 0}).json()["results"]] == [client.pk]
    assert [r["id"] for r in api.get(URL, {"is_active": "false"}).json()["results"]] == [client.pk]
