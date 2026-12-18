"""U3b Phase A: own-level refusal, names and shared-runtime disclosure."""

import pytest

from base.accounts.authority import AuthorityContext, visible_clients
from base.accounts.models import RoleCapability
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.model_urls import model_url
from base.tests.permission_surface_helpers import principal
from fleet.tests.agents_helpers import make_host, make_operation

from .discovery_access_helpers import seed_resource

pytestmark = pytest.mark.django_db


def test_consultant_hosts_and_scans_refuse_and_details_hide(world):
    user = principal(world)  # a functional consultant scoped to client A
    host = make_host("surface-host")
    runtime = seed_resource(host, "surface-runtime", world.envs["A1-stg"])
    api = api_as(user)
    assert list(
        visible_clients(AuthorityContext.for_user(user)).values_list("name", flat=True)
    ) == [world.a.name]
    for kind, pk in (("hosts", host.pk), ("scans", runtime.last_scan_id)):
        for params in ({}, {"search": "surface"}, {"ordering": "identity"}, {"environment": "999"}):
            assert api.get(model_url(kind), params).status_code == 403
        hidden = api.get(model_url(f"{kind}/{pk}"))
        missing = api.get(model_url(f"{kind}/999999"))
        assert hidden.status_code == missing.status_code == 403
        assert hidden.content == missing.content
    for kind in ("clients", "projects", "environments", "operations", "resources"):
        assert api.get(model_url(kind)).status_code == 200


@pytest.mark.parametrize("role", ["developer", "functional_consultant", "administrator"])
def test_related_names_follow_openable_objects(world, role):
    user = make_admin("surface-admin") if role == "administrator" else principal(world, role)
    api = api_as(user)
    project = api.get(f"/api/v1/models/tenancy.project/{world.a1.pk}").json()
    env = api.get(f"/api/v1/models/tenancy.environment/{world.envs['A1-stg'].pk}").json()
    assert project["client_name"] == env["client_name"] == world.a.name
    assert env["project_name"] == world.a1.name
    op = make_operation()
    op.targets = [
        {"type": kind, "id": obj.pk}
        for kind, obj in (
            ("client", world.a),
            ("project", world.a1),
            ("environment", world.envs["A1-stg"]),
        )
    ]
    op.save()
    # Visibility is indexed by OperationTarget rows, independent of the serialized targets.
    from fleet.operations.models import OperationTarget

    OperationTarget.objects.filter(operation=op).delete()
    OperationTarget.objects.create(operation=op, client=world.a, target_client=world.a)
    targets = api.get(f"/api/v1/models/operations.operation/{op.pk}").json()["targets"]
    assert targets[0]["name"] == world.a.name
    assert targets[1]["name"] == world.a1.name
    assert targets[2]["name"] == world.envs["A1-stg"].name


def test_host_name_and_shared_runtime_flag(world):
    user = principal(world, "developer")
    host = make_host("surface-host")
    runtime = seed_resource(host, "surface-runtime", world.envs["A1-stg"])
    runtime.derived = {
        "scope": [
            {"environment": world.envs["A1-stg"].pk, "client": world.a.pk, "database": "mine"},
            {
                "environment": world.envs["B1-stg"].pk,
                "client": world.b.pk,
                "database": "SECRET-OTHER",
            },
        ]
    }
    runtime.save()
    api = api_as(user)
    url = f"/api/v1/models/discovery.resource/{runtime.pk}"
    data = api.get(url).json()
    assert "host_name" not in data and data["host"] == host.pk
    assert data["also_serves_outside_scope"] is True
    assert "SECRET-OTHER" not in str(data)
    runtime.derived["scope"] = runtime.derived["scope"][:1]
    runtime.save()
    assert api.get(url).json()["also_serves_outside_scope"] is False
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all"
    )
    assert api.get(url).json()["host_name"] == host.name
    assert (
        api.get(f"/api/v1/models/discovery.scan/{runtime.last_scan_id}").json()["host_name"]
        == host.name
    )
    admin_data = api_as(make_admin("surface-admin")).get(url).json()
    assert "also_serves_outside_scope" not in admin_data
