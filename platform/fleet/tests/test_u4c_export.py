"""Read real streamed CSV files back; prove scope, trimming, formula safety and batching."""

import csv
import io
import json
from typing import Any
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.models import ColumnPreference
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal
from base.tracking import track
from fleet.operations import services
from fleet.operations.models import Operation

from .operations_helpers import set_state

pytestmark = pytest.mark.django_db


def exported(api: Any, model: str, **params: Any) -> tuple[Any, list[list[str]]]:
    response = api.get(f"/api/v1/exports/{model}", params)
    assert response.status_code == 200, response.content if not response.streaming else response
    content = b"".join(response.streaming_content)
    assert content.startswith(b"\xef\xbb\xbf")
    return response, list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_environment_export_scope_columns_filter_order_and_audit(world, role):
    user = make_admin("export-admin") if role == "administrator" else principal(world, role)
    api = api_as(user)
    response, rows = exported(api, "tenancy.Environment", ordering="-name", group_by="kind")
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Cache-Control"] == "no-store"
    assert response["Content-Disposition"].startswith('attachment; filename="environments-')
    assert len(rows) == (6 if role == "administrator" else 4)
    assert "Client" in rows[0]
    assert "password" not in str(rows)
    if role != "administrator":
        assert all("B1" not in str(row) for row in rows)
    assert {row[1] for row in rows[1:]} == {"Production", "Staging"}
    # "Last checked" is a column one switches on, so it is exported only then
    assert "Status" in rows[0] and "Last checked" not in rows[0]
    assert all(row[rows[0].index("Project")] in {"A1", "A2", "B1"} for row in rows[1:])
    event = AuditEvent.objects.filter(action="list.exported").get()
    assert event.actor_id == user.pk
    assert event.detail["model"] == "tenancy.Environment"
    assert event.detail["row_count"] == len(rows) - 1
    assert json.loads(event.detail["filters"]) == {"ordering": "-name", "group_by": "kind"}
    _, filtered = exported(
        api, "tenancy.Environment", filter="staging", search="A1", ordering="-name"
    )
    assert [row[0] for row in filtered[1:]] == ["A1-stg"]
    _, hidden = exported(api, "tenancy.Environment", project=world.b1.pk)
    assert len(hidden) == (3 if role == "administrator" else 1)
    ColumnPreference.objects.create(
        user=user,
        view_key="environments.list",
        columns=["project_name", "name", "password", "client_name"],
    )
    _, chosen = exported(api, "tenancy.Environment")
    assert chosen[0] == ["Environment", "Project", "Client"]


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_operation_export_whole_scope_names_status_person_and_exact_times(world, role):
    admin = make_admin("op-export-admin")
    admin.first_name = "Requesting"
    admin.last_name = "Person"
    admin.save()
    track(admin, None)
    for index, targets in enumerate((["A1-stg"], ["B1-stg"], ["A1-stg", "B1-stg"])):
        operation, _ = services.create_operation(
            admin,
            action_type="noop.echo",
            action_version=1,
            targets=[{"type": "environment", "id": world.envs[key].pk} for key in targets],
            arguments={"message": "CSV proof"},
            idempotency_key=f"export-{index}",
        )
        set_state(Operation.objects.filter(pk=operation.pk), "canceled")
    api = api_as(admin if role == "administrator" else principal(world, role))
    response, rows = exported(api, "operations.Operation")
    assert len(rows) == (4 if role == "administrator" else 2)
    assert all(row[1] == "Cancelled" for row in rows[1:])
    assert "Requested by" in rows[0]
    assert all(row[4] == "Requesting Person" for row in rows[1:])
    for row in rows[1:]:
        assert "T" in row[3] and (row[3].endswith("Z") or "+00:00" in row[3])
        assert "A1-stg" in row[2] or role == "administrator"
    if role != "administrator":
        assert "B1-stg" not in str(rows)
    assert response["X-Export-Truncated"] == "false"


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"])
def test_csv_formula_prefixing_and_quoting(world, prefix):
    name = f'{prefix}test,"Unicode 日本語"\nsecond line'
    Environment.objects.filter(pk=world.envs["A1-stg"].pk).update(name=name)
    api = api_as(principal(world, "developer"))
    _, rows = exported(api, "tenancy.Environment", project=world.a1.pk, kind="staging")
    assert rows[1][0] == "'" + name
    assert len(rows[1]) == len(rows[0])


def test_cap_notice_in_file_and_header_and_audited_actual_rows(world):
    api = api_as(make_admin("cap-export-admin"))
    Setting.objects.filter(key="base.export_row_limit").update(value="3")
    forget()
    with patch("base.view_engine.csv_export.BATCH_SIZE", 2):
        response, rows = exported(api, "tenancy.Environment")
    assert response["X-Export-Truncated"] == "true"
    assert response["X-Export-Row-Limit"] == "3"
    assert len(rows) == 5
    assert rows[-1] == ["Export limited to 3 rows. Narrow the list to export more."]
    event = AuditEvent.objects.get(action="list.exported")
    assert event.detail["row_count"] == 3
    assert event.detail["truncated"] is True


def test_export_query_count_is_fixed_within_a_batch(world):
    api = api_as(make_admin("batch-export-admin"))
    with CaptureQueriesContext(connection) as one:
        exported(api, "tenancy.Environment", project=world.a2.pk)
    with CaptureQueriesContext(connection) as many:
        exported(api, "tenancy.Environment")
    assert len(one) == len(many)


@pytest.mark.parametrize("path", ["agents.Host", "missing.Model"])
def test_export_forbidden_list_and_unknown_list_are_identical_404(world, path):
    assert api_as(principal(world)).get(f"/api/v1/exports/{path}").status_code == 404


def test_export_rejects_trimmed_grouping_and_ordering(world):
    api = api_as(principal(world))
    for params in ({"group_by": "password"}, {"ordering": "password"}, {"filter": "unknown"}):
        assert api.get("/api/v1/exports/tenancy.Environment", params).status_code == 400
