"""Decision 0176 Q3: audit rows name their target by model and id, never by a protecting foreign
key, so access history never blocks deleting a client (BASE-01). A client with history (projects,
environments, operations, grants) is archived instead; only one with none can be deleted."""

from typing import Any, cast

import pytest
from django.db.models import PROTECT
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import Role, User
from base.audit.models import AuditEvent
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import make_admin, make_user

pytestmark = pytest.mark.django_db


def api_as(user: User) -> APIClient:
    client = APIClient()
    client.default_format = "json"
    client.force_authenticate(user)
    return client


@pytest.fixture
def admin():
    return make_admin("q3-boss")


def test_an_audit_row_has_no_protecting_link_to_a_deletable_model():
    for field in AuditEvent._meta.get_fields():
        related = getattr(field, "related_model", None)
        if related is Client:
            assert cast(Any, field).remote_field.on_delete is not PROTECT


def test_a_client_whose_only_history_is_revoked_grants_can_be_deleted(admin):
    client = Client.objects.create(name="Acme", slug="acme")
    person = make_user("q3-person")
    grant = services.create_grant(admin, person, Role.objects.get(key="developer"), client)
    services.revoke_grant(admin, grant)
    assert not client.grant_set.exists()

    response = api_as(admin).delete(f"/api/v1/models/tenancy.client/{client.pk}")

    assert response.status_code == 204, response.content
    kept = AuditEvent.objects.filter(action__in=("grant.created", "grant.revoked"))
    assert kept.count() == 2
    for row in kept:  # the rows still say which client, by model and id, in detail
        assert (row.detail["scope_type"], row.detail["scope_id"]) == ("client", client.pk)
        assert row.client_id is None


def test_a_client_with_a_current_grant_is_refused_and_told_to_archive(admin):
    client = Client.objects.create(name="Acme", slug="acme")
    services.create_grant(admin, make_user("q3-dev"), Role.objects.get(key="developer"), client)
    response = api_as(admin).delete(f"/api/v1/models/tenancy.client/{client.pk}")
    assert response.status_code == 409
    assert "archive" in response.content.decode().lower()
    assert Client.objects.filter(pk=client.pk).exists()


@pytest.mark.parametrize("history", ["project", "environment"])
def test_a_client_with_projects_or_environments_is_refused_and_told_to_archive(admin, history):
    client = Client.objects.create(name="Acme", slug="acme")
    project = Project.objects.create(client=client, name="ERP")
    if history == "environment":
        Environment.objects.create(project=project, client=client, name="p", kind="production")
    response = api_as(admin).delete(f"/api/v1/models/tenancy.client/{client.pk}")
    assert response.status_code == 409
    assert "archive" in response.content.decode().lower()


def test_a_client_with_no_history_is_deleted(admin):
    client = Client.objects.create(name="Fresh", slug="fresh")
    assert api_as(admin).delete(f"/api/v1/models/tenancy.client/{client.pk}").status_code == 204
    assert not Client.objects.filter(pk=client.pk).exists()


def test_a_deleted_clients_rows_are_found_by_model_and_id(admin):
    client = Client.objects.create(name="Gone", slug="gone")
    api_as(admin).patch(f"/api/v1/models/tenancy.client/{client.pk}", {"name": "Gone2"})
    api_as(admin).delete(f"/api/v1/models/tenancy.client/{client.pk}")
    rows = AuditEvent.objects.filter(target_type="tenancy.client", target_id=str(client.pk))
    assert {r.action for r in rows} >= {"client.updated", "client.deleted"}
