"""U3b role configuration and defence-in-depth related-field scope."""

from typing import Any

import pytest
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts import level_sets
from base.accounts.models import Grant, Role, RoleCapability
from base.audit.models import AuditEvent
from base.tenancy.api import EnvironmentSerializer, ProjectSerializer
from base.tests.actions_helpers import ROLES, actor
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tracking import track
from fleet.tests.agents_helpers import make_host

from .discovery_access_helpers import seed_resource

pytestmark = pytest.mark.django_db
URL = "/api/v1/role-capability-levels"


@pytest.mark.parametrize("role", ROLES)
def test_role_levels_require_administrator(world, role):
    admin = make_admin("levels-admin")
    user = actor(world, role, admin)
    api = api_as(user)
    before = dict(
        RoleCapability.objects.filter(role__key="developer").values_list("capability", "level")
    )
    read = api.get(URL, {"role": "developer"})
    changed = api.patch(
        URL, {"role": "developer", "levels": {"discover_hosts": "all"}}, format="json"
    )
    assert read.status_code == (200 if role == "administrator" else 403)
    assert changed.status_code == (200 if role == "administrator" else 403)
    if role != "administrator":
        assert (
            dict(
                RoleCapability.objects.filter(role__key="developer").values_list(
                    "capability", "level"
                )
            )
            == before
        )
        assert not AuditEvent.objects.filter(action="role.capability_changed").exists()


@pytest.mark.parametrize(
    "capability,level",
    [
        ("discover_hosts", "all"),
        ("discover_hosts", "none"),
        ("adopt_inventory", "all"),
        ("adopt_inventory", "assigned"),
        ("adopt_inventory", "none"),
        ("add_servers", "all"),
        ("add_servers", "none"),
    ],
)
def test_valid_role_levels_and_change_audit(capability, level):
    api = api_as(make_admin("levels-admin"))
    row = RoleCapability.objects.get(role__key="developer", capability=capability)
    row.level = "all" if level == "none" else "none"
    row.save()
    before = row.level
    response = api.patch(URL, {"role": "developer", "levels": {capability: level}}, format="json")
    assert response.status_code == 200
    row.refresh_from_db()
    assert row.level == level
    event = AuditEvent.objects.get(action="role.capability_changed")
    assert event.detail == {
        "role": "developer",
        "capability": capability,
        "level_before": before,
        "level_after": level,
    }
    before_read = AuditEvent.objects.count()
    data = api.get(URL, {"role": "developer"}).json()
    assert set(data["levels"]) == set(level_sets.LEVELS)  # all 19 (0135)
    assert data["levels"][capability] == level
    assert AuditEvent.objects.count() == before_read
    assert (
        api.patch(
            URL, {"role": "developer", "levels": {capability: level}}, format="json"
        ).status_code
        == 200
    )
    assert AuditEvent.objects.filter(action="role.capability_changed").count() == 1


def test_invalid_levels_and_mixed_invalid_changes_are_refused():
    api = api_as(make_admin("levels-admin"))
    before = list(RoleCapability.objects.order_by("pk").values_list("pk", "level"))
    invalid: list[Any] = [
        {},
        {"discover_hosts": "assigned"},
        {"adopt_inventory": "own"},
        {"discover_hosts": "all", "adopt_inventory": "own"},
        {"unknown": "all"},
    ]
    for levels in invalid:
        response = api.patch(URL, {"role": "developer", "levels": levels}, format="json")
        assert response.status_code == 400
    assert (
        api.patch(
            URL,
            {
                "role": "developer",
                "levels": {"discover_hosts": "all"},
                "approve_prod_change": "all",
            },
            format="json",
        ).status_code
        == 400
    )
    assert api.get(URL).status_code == 400
    assert api.get(URL, {"role": "missing"}).status_code == 400
    assert list(RoleCapability.objects.order_by("pk").values_list("pk", "level")) == before
    assert not AuditEvent.objects.filter(action="role.capability_changed").exists()


def test_levels_take_effect_on_next_request_and_change_navigation(world):
    admin = make_admin("levels-admin")
    user = make_user("levels-dev")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    resource = seed_resource(make_host("levels-host"), "levels-db", world.envs["A1-stg"])
    resource.kind, resource.state = "database", "candidate"
    resource.save()
    track(resource, None)
    api, admin_api = api_as(user), api_as(admin)
    before = api.get("/api/v1/navigation").json()
    url = f"/api/v1/models/discovery.resource/{resource.pk}"
    assert api.get(url).json()["actions"]["adopt"]["allowed"] is False
    assert (
        admin_api.patch(
            URL,
            {
                "role": "developer",
                "levels": {"discover_hosts": "all", "adopt_inventory": "assigned"},
            },
            format="json",
        ).status_code
        == 200
    )
    assert api.get("/api/v1/navigation").json()["hash"] != before["hash"]
    assert api.get(url).json()["actions"]["adopt"]["allowed"] is True
    assert (
        api.post(
            url + "/actions/accept", {"environment": world.envs["A1-stg"].pk}, format="json"
        ).status_code
        == 200
    )
    assert (
        admin_api.patch(
            URL,
            {"role": "developer", "levels": {"discover_hosts": "none", "adopt_inventory": "none"}},
            format="json",
        ).status_code
        == 200
    )
    assert api.get("/api/v1/navigation").json() == before
    assert api.get(url).json()["actions"]["edit"]["allowed"] is False


def test_related_fields_use_scope_before_writes_and_fail_closed_without_request(world):
    user = make_user("field-dev")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    request = Request(APIRequestFactory().post("/"))
    request.user = user
    context = {"request": request}
    for serializer, field, own, other in (
        (ProjectSerializer, "client", world.a.pk, world.b.pk),
        (EnvironmentSerializer, "project", world.a1.pk, world.b1.pk),
    ):
        body = {"name": "New", "kind": "staging", field: other}
        data = serializer(data=body, context=context)
        assert not data.is_valid() and field in data.errors
        body[field] = own
        assert serializer(data=body, context=context).is_valid()
        assert not serializer(data=body).is_valid()
    for client, status in ((world.a, 201), (world.b, 400)):  # a developer adds where they reach
        body = {"client": client.pk, "name": "New"}
        answer = api_as(user).post("/api/v1/models/tenancy.project/", body, format="json")
        assert answer.status_code == status
