"""U4b create permissions and serializer-owned input descriptions."""

from dataclasses import replace
from unittest.mock import patch

import pytest

from base.accounts.authority import AuthorityContext
from base.accounts.list_permissions import may_use_list
from base.accounts.scoping import authority_of
from base.audit.models import AuditEvent
from base.tenancy.models import Client
from base.view_engine.checks import validate
from base.view_engine.declarations import Input
from base.view_engine.registry import declarations

from .authority_helpers import world as world
from .invitations_grants_helpers import api_as, make_admin
from .model_urls import model_url
from .permission_surface_helpers import principal
from .view_engine_helpers import request_for

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("count", [1, 2])
def test_delete_reason_names_the_client_and_project_count(world, count):
    from base.tenancy.models import Project

    api = api_as(make_admin("plain-delete-admin"))
    client = Client.objects.create(name="Plain client", slug="plain-client")
    for index in range(count):
        Project.objects.create(client=client, name=f"Project {index}")
    reason = api.get(f"/api/v1/models/tenancy.client/{client.pk}").json()["actions"]["delete"]
    assert reason == {
        "allowed": False,
        "reason": f"This client still has {count} {'project' if count == 1 else 'projects'}. "
        "Archive it instead: choose Deactivate.",
    }


@pytest.mark.parametrize(
    "model,endpoint", [("Project", "projects"), ("Environment", "environments")]
)
@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_project_environment_create_parity_and_edit(world, model, endpoint, role):
    user = make_admin("related-admin") if role == "administrator" else principal(world, role)
    api = api_as(user)
    metadata = api.get(f"/api/v1/views/tenancy.{model}").json()
    body = (
        {"name": "Related record", "client": world.a.pk}
        if model == "Project"
        else {"name": "Related record", "project": world.a1.pk, "kind": "staging"}
    )
    response = api.post(model_url(endpoint), body, format="json")
    adds = role == "administrator" or model == "Project"
    assert metadata["create"]["allowed"] == (response.status_code == 201) == adds
    if adds:  # who may add one sees it, and only an administrator changes or deletes it
        one = model_url(f"{endpoint}/{response.json()['id']}")
        changes = role == "administrator"
        edited = api.patch(one, {"name": "Edited related"}, format="json").status_code
        assert edited == (200 if changes else 403)
        assert api.delete(one).status_code == (204 if changes else 403)


def test_route_alias_obeys_the_same_metadata_gate(world):
    api = api_as(principal(world, "functional_consultant"))
    assert api.get("/api/v1/views/hosts").status_code == 404
    assert (
        api.get("/api/v1/views/projects").json() == api.get("/api/v1/views/tenancy.Project").json()
    )


@pytest.mark.parametrize(
    "role", ["administrator", "developer", "functional_consultant", "operations"]
)
def test_create_payload_matches_forged_valid_post_without_auditing_metadata(world, role):
    user = make_admin("forms-admin") if role == "administrator" else principal(world, role)
    api = api_as(user)
    before = AuditEvent.objects.count()
    response = api.get("/api/v1/views/tenancy.Client")
    assert AuditEvent.objects.count() == before
    allowed = response.json()["create"]["allowed"] if response.status_code == 200 else False
    forged = api.post(
        "/api/v1/models/tenancy.client/",
        {"name": "Created client", "slug": "created"},
        format="json",
    )
    assert allowed == (forged.status_code == 201) == (role != "operations")
    assert Client.objects.filter(slug="created").exists() == allowed
    if not allowed:
        assert AuditEvent.objects.count() == before + 1


def test_declared_input_must_be_writable_in_serializer():
    models = declarations()
    client = models["tenancy.Client"]
    bad = replace(client, form=replace(client.form, children=(Input(key="id", field="id"),)))
    assert "Input field is not writable: id" in validate(bad, models)


def test_short_name_validation_uses_plain_words(world):
    api = api_as(make_admin("short-name-admin"))
    response = api.post(
        "/api/v1/models/tenancy.client/",
        {"name": "New client", "slug": "has spaces"},
        format="json",
    )
    assert response.status_code == 400
    assert response.json()["slug"] == ["Use letters, numbers, underscores or hyphens."]
    duplicate = api.post(
        "/api/v1/models/tenancy.client/",
        {"name": "Another client", "slug": world.a.slug},
        format="json",
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["slug"] == ["A client already uses this short name."]


def test_post_probe_reuses_authority_without_changing_the_original_method(world):
    from base.tenancy.api import ClientViewSet

    request = request_for(make_admin("probe-admin"))
    context = authority_of(request)
    with patch.object(AuthorityContext, "for_user", side_effect=AssertionError("Context rebuilt")):
        assert may_use_list(request, ClientViewSet, "POST")
    assert request.method == "GET" and authority_of(request) is context


def test_input_constraints_come_from_bound_serializer(world):
    from base.view_engine.trimming import trimmed

    user = make_admin("input-admin")
    form = trimmed(declarations()["tenancy.Client"], request_for(user))["form"]
    name = form["children"][1]["children"][0]
    assert name["field"] == "name"
    assert name["input"] == {"required": True, "type": "text", "max_length": 200}


def test_per_person_read_only_serializer_field_never_becomes_an_input(world, monkeypatch):
    from base.tenancy.api import ClientSerializer
    from base.view_engine.trimming import trimmed

    original = ClientSerializer.get_fields

    def person_fields(serializer):
        fields = original(serializer)
        fields["slug"].read_only = True
        return fields

    monkeypatch.setattr(ClientSerializer, "get_fields", person_fields)
    user = make_admin("readonly-input-admin")
    form = trimmed(declarations()["tenancy.Client"], request_for(user))["form"]
    short_name = form["children"][1]["children"][1]
    assert short_name["type"] == "field" and "input" not in short_name
