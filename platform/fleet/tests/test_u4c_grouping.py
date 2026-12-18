"""Group counts and names obey the exact same boundary as list rows."""

from dataclasses import replace
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.tenancy.api import EnvironmentSerializer
from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.model_urls import model_url
from base.tests.permission_surface_helpers import principal
from base.view_engine.checks import check_views
from base.view_engine.declarations import GroupBy
from base.view_engine.registry import declarations
from fleet.operations import services
from fleet.operations.models import Operation

from .operations_helpers import set_state

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "group",
    [
        GroupBy(key="password", field="name", label="Secret"),
        GroupBy(key="kind", field="password", label="Secret"),
        GroupBy(key="kind", field="kind", label_field="password", label="Secret"),
    ],
)
def test_group_allowlist_system_check(group):
    models = declarations()
    env = models["tenancy.Environment"]
    invalid = replace(env, list=replace(env.list, group_by=(group,)))
    with patch("base.view_engine.checks.declarations", return_value={env.model: invalid}):
        errors = check_views()
    assert any(error.id == "view_engine.E001" and "Group-by" in error.msg for error in errors)


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_environment_groups_use_scope_filters_search_and_names(world, role):
    user = make_admin("group-admin") if role == "administrator" else principal(world, role)
    api = api_as(user)
    endpoint = "/api/v1/models/tenancy.environment/"
    response = api.get(endpoint, {"group_by": "kind"})
    assert response.status_code == 200
    data = response.json()
    expected = 5 if role == "administrator" else 3
    assert data["count"] == expected
    assert sum(group["count"] for group in data["groups"]) == expected
    assert not data["has_more"]
    assert {group["label"] for group in data["groups"]} == {"Production", "Staging"}
    for group in data["groups"]:
        rows = api.get(endpoint, {"kind": group["value"]}).json()
        assert rows["count"] == group["count"]
    filtered = api.get(endpoint, {"group_by": "project", "filter": "staging", "search": "A1"})
    assert filtered.json() == {
        "groups": [{"value": world.a1.pk, "label": "A1", "count": 1}],
        "count": 1,
        "has_more": False,
    }
    # Direct equality filters remain part of the grouped queryset too.
    assert api.get(endpoint, {"group_by": "kind", "project": world.b1.pk}).json()["count"] == (
        2 if role == "administrator" else 0
    )
    groups = api.get("/api/v1/views/tenancy.Environment").json()["list"]["group_by"]
    assert {group["key"] for group in groups} == {"kind", "project", "client"}
    client_groups = api.get(endpoint, {"group_by": "client"})
    assert client_groups.status_code == 200
    assert {group["label"] for group in client_groups.json()["groups"]} == (
        {"A", "B"} if role == "administrator" else {"A"}
    )


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_operation_groups_use_whole_operation_scope_and_widget_words(world, role):
    admin = make_admin("operation-group-admin")
    for name, targets, state in (
        ("visible", ["A1-stg"], "running"),
        ("hidden", ["B1-stg"], "running"),
        ("mixed", ["A1-stg", "B1-stg"], "failed"),
    ):
        operation, _ = services.create_operation(
            admin,
            action_type="noop.echo",
            action_version=1,
            targets=[{"type": "environment", "id": world.envs[key].pk} for key in targets],
            arguments={"message": "Grouping proof"},
            idempotency_key=name,
        )
        set_state(Operation.objects.filter(pk=operation.pk), state)
    api = api_as(admin if role == "administrator" else principal(world, role))
    data = api.get("/api/v1/models/operations.operation/?group_by=status").json()
    assert data["count"] == (3 if role == "administrator" else 1)
    assert {group["label"] for group in data["groups"]} == (
        {"Running", "Failed"} if role == "administrator" else {"Running"}
    )
    filtered = api.get("/api/v1/models/operations.operation/?group_by=status&filter=failed").json()
    assert filtered["count"] == (1 if role == "administrator" else 0)
    assert (
        api.get("/api/v1/models/operations.operation/?group_by=status&search=environment").json()
        == data
    )
    for group in data["groups"]:
        assert (
            api.get(f"/api/v1/models/operations.operation/?status={group['value']}").json()["count"]
            == group["count"]
        )


@pytest.mark.parametrize("endpoint", ["environments", "operations"])
@pytest.mark.parametrize("value", ["", "password", "kind,state", "requester"])
def test_invalid_group_parameters_are_400(world, endpoint, value):
    response = api_as(make_admin("bad-group-admin")).get(model_url(endpoint), {"group_by": value})
    assert response.status_code == 400
    assert "group_by" in response.json()


def test_groups_one_aggregate_query_and_limit_has_full_total(world):
    projects = Project.objects.bulk_create(
        [Project(client=world.a, name=f"Group {number:03}") for number in range(102)]
    )
    Environment.objects.bulk_create(
        [
            Environment(project=project, client=world.a, name=project.name, kind="staging")
            for project in projects
        ]
    )
    api = api_as(make_admin("limit-group-admin"))
    with CaptureQueriesContext(connection) as queries:
        data = api.get("/api/v1/models/tenancy.environment/?group_by=project").json()
    assert len(data["groups"]) == 100
    assert data["has_more"] is True
    assert data["count"] == 107
    aggregates = [query["sql"] for query in queries if "COUNT(DISTINCT" in query["sql"]]
    assert len(aggregates) == 1
    assert "OVER ()" in aggregates[0]
    assert "LIMIT 101" in aggregates[0]


def test_grouping_rechecks_serializer_visibility_and_validates_page_size(world):
    api = api_as(make_admin("group-visible-admin"))
    with patch.object(EnvironmentSerializer, "visible_fields", return_value={"id", "name"}):
        assert api.get("/api/v1/models/tenancy.environment/?group_by=kind").status_code == 400
        assert api.get("/api/v1/views/tenancy.Environment").json()["list"]["group_by"] == []
    response = api.get("/api/v1/models/tenancy.environment/?group_by=kind&page_size=101")
    assert response.status_code == 400 and "page_size" in response.json()
    response = api.get("/api/v1/models/tenancy.environment/?group_by=kind&cursor=invalid")
    assert response.status_code == 400 and "cursor" in response.json()
