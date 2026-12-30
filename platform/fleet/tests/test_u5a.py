"""Calendar groups, scoped Projects grouping and bounded client-count work."""

import json
from datetime import datetime
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal
from fleet.operations import services
from fleet.operations.models import Operation

pytestmark = pytest.mark.django_db


def operation_at(admin: Any, env: Environment, stamp: str, index: int) -> str:
    operation, _ = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": env.pk}],
        arguments={"message": "Calendar proof"},
        idempotency_key=f"calendar-{index}",
    )
    Operation.objects.filter(pk=operation.pk).update(created_at=stamp, updated_at=stamp)
    return str(operation.pk)


@pytest.mark.parametrize("field", ["created_at", "updated_at"])
@pytest.mark.parametrize("period", ["day", "week", "month", "year"])
def test_calendar_groups_expand_by_validated_ranges(world, field, period):
    admin = make_admin("calendar-admin")
    api = api_as(admin)
    # Midnight in New York is 04:00 UTC before the November DST transition.
    ids = [
        operation_at(admin, world.envs["A1-stg"], stamp, index)
        for index, stamp in enumerate(
            [
                "2026-10-31T03:59:59+00:00",
                "2026-11-01T03:59:59+00:00",
                "2026-11-01T04:00:00+00:00",
                "2026-11-02T05:00:00+00:00",
                "2026-12-01T05:00:00+00:00",
            ]
        )
    ]
    response = api.get(
        "/api/v1/models/operations.operation/",
        {"group_by": f"{field}:{period}", "timezone": "America/New_York"},
    )
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["count"] == len(ids)
    expanded: list[str] = []
    for group in data["groups"]:
        domain = group["domain"]
        assert domain[0] == "&" and domain[1][:2] == [field, ">="] and domain[2][:2] == [field, "<"]
        assert datetime.fromisoformat(domain[1][2]).tzinfo is not None
        assert datetime.fromisoformat(domain[2][2]).tzinfo is not None
        rows = api.get(
            "/api/v1/models/operations.operation/", {"domain": json.dumps(domain)}
        ).json()
        assert rows["count"] == group["count"]
        expanded.extend(row["id"] for row in rows["results"])
    assert sorted(expanded) == sorted(ids)
    if period == "month":
        november = next(group for group in data["groups"] if group["label"] == "November 2026")
        assert november["count"] == 2
        assert november["domain"][1][2] == "2026-11-01T00:00:00-04:00"
        assert november["domain"][2][2] == "2026-12-01T00:00:00-05:00"
        assert (
            api.get(
                "/api/v1/models/operations.operation/",
                {"group_by": field, "timezone": "America/New_York"},
            ).json()
            == data
        )


@pytest.mark.parametrize(
    "key",
    [
        "created_at:quarter",
        "created_at:MONTH",
        "created_at:",
        "created_at:month:day",
        "state:month",
        "name",
    ],
)
def test_fifth_date_period_is_rejected(world, key):
    api = api_as(make_admin("bad-calendar-admin"))
    response = api.get("/api/v1/models/operations.operation/", {"group_by": key})
    assert response.status_code == 400 and "group_by" in response.json()


def test_date_timezone_and_readable_groups(world):
    api = api_as(make_admin("calendar-options-admin"))
    assert (
        api.get(
            "/api/v1/models/operations.operation/",
            {"group_by": "created_at", "timezone": "bad/zone"},
        ).status_code
        == 400
    )
    groups = api.get("/api/v1/views/operations.Operation").json()["list"]["group_by"]
    assert next(group for group in groups if group["key"] == "created_at")["periods"] == [
        "day",
        "week",
        "month",
        "year",
    ]
    assert api.get("/api/v1/models/tenancy.environment/?group_by=name").status_code == 400
    data = api.get("/api/v1/models/tenancy.project/?group_by=client").json()
    assert data["count"] == Project.objects.count()
    assert {group["label"] for group in data["groups"]} == {world.a.name, world.b.name}


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_project_and_date_groups_remain_scoped(world, role):
    admin = make_admin("scoped-calendar-admin")
    visible = operation_at(admin, world.envs["A1-stg"], "2026-11-02T05:00:00+00:00", 1)
    operation_at(admin, world.envs["B1-stg"], "2026-11-02T05:00:00+00:00", 2)
    api = api_as(principal(world, role))
    groups = api.get("/api/v1/models/operations.operation/?group_by=created_at:month").json()
    assert groups["count"] == 1
    rows = api.get(
        "/api/v1/models/operations.operation/",
        {"domain": json.dumps(groups["groups"][0]["domain"])},
    ).json()
    assert [row["id"] for row in rows["results"]] == [visible]
    response = api.get("/api/v1/models/tenancy.project/?group_by=client")
    assert response.json() == {
        "groups": [{"value": world.a.pk, "label": world.a.name, "count": 2}],
        "count": 2,
        "has_more": False,
    }


@pytest.mark.parametrize("period", ["day", "week", "month", "year"])
def test_saved_date_period_survives_application(world, period):
    api = api_as(make_admin("saved-calendar-admin"))
    response = api.post(
        "/api/v1/models/accounts.savedfilter/",
        {
            "model": "operations.Operation",
            "name": "Calendar",
            "shared": True,
            "presets": [],
            "search": "",
            "ordering": "",
            "group_by": f"created_at:{period}",
        },
        format="json",
    )
    assert response.status_code == 201, response.content
    assert response.json()["group_by"] == f"created_at:{period}"
    reader = api_as(principal(world, "developer"))
    assert (
        reader.get("/api/v1/models/accounts.savedfilter/?model=operations.Operation").json()[
            "results"
        ][0]["group_by"]
        == f"created_at:{period}"
    )


def test_clients_counts_are_constant_and_match_attention(world, django_assert_max_num_queries):
    api = api_as(make_admin("client-count-admin"))
    counts = []
    for number in (2, 20):
        for index in range(Client.objects.count(), number):
            client = Client.objects.create(name=f"Count {index}", slug=f"count-{index}")
            project = Project.objects.create(client=client, name=f"Count {index}")
            Environment.objects.create(
                project=project, client=client, name=f"Count {index}", kind="staging"
            )
        # one query for each source of Attention, as many for 20 clients as for 2; the last three
        # are backups that SHISO did not start, Odoo Enterprise in the last backup of each database,
        # and repositories that were not reached for one day
        with django_assert_max_num_queries(16), CaptureQueriesContext(connection) as queries:
            response = api.get("/api/v1/models/tenancy.client/?page_size=100")
            assert response.status_code == 200
            rows = response.json()["results"]
        counts.append(len(queries))
        assert len(rows) == number
        for row in rows:
            lines = api.get("/api/v1/attention", {"client": row["id"]}).json()["results"]
            assert row["attention_count"] == sum(line["count"] for line in lines)
    assert counts[0] == counts[1]
    print(f"Clients query counts (2, 20): {counts}")
