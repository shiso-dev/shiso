"""A list's rows replace what is stored, so each is judged as a whole record, also in a PATCH."""

import pytest
from rest_framework.test import APIClient

from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import make_channel

pytestmark = pytest.mark.django_db
CLIENTS = "/api/v1/models/tenancy.client/"
CHANNELS = "/api/v1/models/monitoring.channel/"
REQUIRED = "This field is required."


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("rows-admin"))
    return client


@pytest.mark.parametrize("cell", ["name", "email"])
def test_a_person_without_a_required_cell_is_refused(api, cell):
    record = Client.objects.create(name="Acme", slug="acme")
    row = {"name": "Ann", "email": "a@example.com"}
    del row[cell]
    answer = api.patch(f"{CLIENTS}{record.pk}", {"contacts": [row]}, format="json")
    assert answer.status_code == 400, answer.content
    assert answer.json()["contacts"] == {"0": {cell: [REQUIRED]}}
    assert not record.contacts.exists()


def test_a_header_without_a_name_is_refused(api):
    channel = make_channel("webhook", url="https://hooks.example.com/x")
    answer = api.patch(f"{CHANNELS}{channel.pk}", {"headers": [{"value": "x"}]}, format="json")
    assert answer.status_code == 400, answer.content
    assert answer.json()["headers"] == {"0": {"name": [REQUIRED]}}
