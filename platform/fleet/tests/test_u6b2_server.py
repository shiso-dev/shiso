"""U6b2: what the operation screens need from the server: the reason a plan was rejected."""

from typing import Any

import pytest

from base.tests.approvals_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import client_target
from fleet.operations.models import Operation, PlanRevision

from .operations_helpers import create

pytestmark = pytest.mark.django_db
REASON = "The plan targets the wrong client."


def rejected(world: Any) -> tuple[Any, Any, Any]:
    dev, admin = make_user("dev"), make_admin()
    grant(dev, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")
    response = api_as(admin).post(
        f"/api/v1/models/operations.operation/{op.pk}/actions/reject",
        {"reason": REASON},
        format="json",
    )
    assert response.status_code == 200, response.content
    return dev, admin, op


def test_detail_carries_the_rejection_reason_also_after_it_was_cancelled(world):
    dev, admin, op = rejected(world)
    for user in (dev, admin):
        assert (
            api_as(user)
            .get(f"/api/v1/models/operations.operation/{op.pk}")
            .json()["rejection_reason"]
            == REASON
        )
    api_as(dev).post(
        f"/api/v1/models/operations.operation/{op.pk}/actions/cancel",
        {"reason": "Not needed"},
        format="json",
    )
    ended = api_as(dev).get(f"/api/v1/models/operations.operation/{op.pk}").json()
    assert (ended["status"], ended["rejection_reason"]) == ("Cancelled", REASON)
    assert ended["passed_approval"] is False


def test_a_plan_that_was_revised_after_the_rejection_was_not_rejected(world):
    dev, _, op = rejected(world)
    url = f"/api/v1/models/operations.operation/{op.pk}"
    PlanRevision.objects.create(operation=op, number=2, content={}, digest="2")
    Operation.objects.filter(pk=op.pk).update(state="waiting_for_approval")
    api_as(dev).post(f"{url}/actions/cancel", {"reason": "Not needed"}, format="json")
    ended = api_as(dev).get(url).json()
    assert (ended["status"], ended["rejection_reason"]) == ("Cancelled", "")


def test_attention_item_for_the_requester_names_the_reason(world):
    dev, _, op = rejected(world)
    [item] = [
        row
        for row in api_as(dev).get("/api/v1/attention").json()["results"]
        if row["kind"] == "rejected_operation"
    ]
    assert item["route"] == f"/operations/{op.pk}"
    assert REASON in item["detail"]
