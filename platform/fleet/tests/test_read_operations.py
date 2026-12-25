"""U3c B: independent disclosure policy, target scope and administrator audit history."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability
from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.permission_surface_helpers import principal
from fleet.operations.models import Operation, PlanRevision
from fleet.operations.read_api import STATUS_WORDS

from .read_operations_helpers import read_operation as read_operation

pytestmark = pytest.mark.django_db


def test_every_state_has_a_status_word_and_the_words_are_the_vocabulary():
    assert set(STATUS_WORDS) == set(Operation.State.values)
    assert set(STATUS_WORDS.values()) == {
        "Queued",
        "Running",
        "Cancelling",
        "Waiting for approval",
        "Rejected",
        "Needs attention",
        "Failed",
        "Cancelled",
        "Succeeded",
    }


@pytest.mark.parametrize(
    "role, level",
    [
        ("administrator", "full"),
        ("developer", "full"),
        ("operations", "full"),
        ("functional_consultant", "sanitized"),
    ],
)
def test_operation_fields_follow_log_level(world, read_operation, role, level):
    admin, operation, task = read_operation
    user = admin if role == "administrator" else principal(world, role)
    api = api_as(user)
    data = api.get(f"/api/v1/models/operations.operation/{operation.pk}").json()
    assert data["status"] == "Waiting for approval"
    assert data["created_at"] and data["updated_at"] and data["summary"]
    assert data["summary"] == data["title"] + "."
    assert not data["title"].endswith(".")
    assert data["title"].startswith("Echo test")
    assert data["targets"][0]["production"] is False
    assert data["requester"]["display_name"] == "Requesting Person"
    assert data["approvals"][0]["approver_display_name"] == "Requesting Person"
    assert ("result" in data) == (level == "full")
    assert ("latest_plan" in data) == (level == "full")
    step = data["steps"][0]
    assert step["id"] == str(task.pk) and step["finished_at"]
    expected = {"id", "type", "title", "state", "status_look", "issued_at", "finished_at"}
    if level == "full":
        expected |= {"needs_attention", "attention_reason"}
    assert set(step) == expected
    if level == "full":
        assert data["result"] == {"message": "***", "token": "***"}
        assert data["latest_plan"]["number"] == 1
    rows = api.get("/api/v1/models/operations.operation/").json()["results"]
    assert all(not {"result", "steps", "latest_plan"} & row.keys() for row in rows)


def test_weakest_cover_wins_and_missing_or_expired_logs_is_summary_only(world, read_operation):
    _, operation, _ = read_operation
    user = make_user("mixed-logs")
    Grant.objects.create(
        user=user, role=Role.objects.get(key="developer"), environment=world.envs["A1-stg"]
    )
    grant = Grant.objects.create(
        user=user,
        role=Role.objects.get(key="functional_consultant"),
        environment=world.envs["A1-prod"],
    )
    operation.targets.append({"type": "environment", "id": world.envs["A1-prod"].pk})
    operation.save()
    url = f"/api/v1/models/operations.operation/{operation.pk}"
    data = api_as(user).get(url).json()
    assert "steps" in data and "result" not in data and "latest_plan" not in data
    # Keep inventory access but remove the second target's log coverage.
    RoleCapability.objects.filter(role=grant.role, capability="view_logs").update(level="none")
    assert "steps" not in api_as(user).get(url).json()
    RoleCapability.objects.filter(role=grant.role, capability="view_logs").update(level="sanitized")
    grant.expires_at = timezone.now() - timedelta(seconds=1)
    grant.save()
    assert "steps" not in api_as(user).get(url).json()


def test_latest_plan_only_and_unseen_production_does_not_leak(world, read_operation):
    admin, operation, _ = read_operation
    PlanRevision.objects.create(
        operation=operation,
        number=2,
        content={"arguments": {"message": "new"}},
        digest="new-digest",
    )
    data = api_as(admin).get(f"/api/v1/models/operations.operation/{operation.pk}").json()
    assert data["latest_plan"]["number"] == 2
    assert "plan_revisions" not in data
    operation.targets = [{"type": "project", "id": world.a1.pk}]
    operation.save()
    staff = make_user("production-hidden")
    Grant.objects.create(
        user=staff, role=Role.objects.get(key="developer"), environment=world.envs["A1-stg"]
    )
    # Existing indexed target still makes the operation visible through the staging grant.
    assert api_as(staff).get(f"/api/v1/models/operations.operation/{operation.pk}").json()[
        "targets"
    ] == [{"type": "project", "id": world.a1.pk, "name": world.a1.name, "production": False}]


def test_audit_history_is_administrator_only_scoped_to_operation_and_missing_is_404(
    world,
    read_operation,
):
    admin, operation, _ = read_operation
    AuditEvent.objects.create(
        actor=admin,
        action="operation.test",
        target_type="operations.operation",
        target_id=str(operation.pk),
        detail={"token": "hidden"},
    )
    AuditEvent.objects.create(actor=admin, action="other.test", target_id="other")
    url = f"/api/v1/operations/{operation.pk}/audit-events"
    for role in ("developer", "functional_consultant"):
        assert api_as(principal(world, role)).get(url).status_code == 403
    response = api_as(admin).get(url).json()
    assert set(response) == {"count", "next", "previous", "results"}
    assert response["count"] > 0
    assert all(row["action"] != "other.test" for row in response["results"])
    assert "hidden" not in str(response)
    missing = (
        "/api/v1/models/operations.operation/00000000-0000-0000-0000-000000000000/audit-events"
    )
    assert api_as(admin).get(missing).status_code == 404


def test_audit_list_query_budget(read_operation, django_assert_num_queries):
    admin, operation, task = read_operation
    AuditEvent.objects.bulk_create(
        [
            AuditEvent(
                actor=admin,
                action="operation.test",
                target_type="operations.operation",
                target_id=str(operation.pk),
            )
            for _ in range(105)
        ]
    )
    AuditEvent.objects.create(
        action="agent_task.needs_attention",
        target_type="agents.agenttask",
        target_id=str(task.pk),
        detail={"reason": "no_result"},
    )
    api = api_as(admin)
    url = f"/api/v1/operations/{operation.pk}/audit-events"
    with CaptureQueriesContext(connection) as queries:
        assert api.get(url, {"page_size": 1}).status_code == 200
    with django_assert_num_queries(len(queries)):
        response = api.get(url, {"page_size": 100})
        assert response.status_code == 200 and len(response.json()["results"]) == 100
    assert response.json()["results"][0]["action"] == "agent_task.needs_attention"
