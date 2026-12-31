"""U6b1: reject, revise, cancel and close-as-failed (API and services, real PostgreSQL)."""

from typing import Any, cast

import pytest

from base.accounts import services as account_services
from base.accounts.models import Role, RoleCapability
from base.audit.models import AuditEvent
from base.tests.approvals_helpers import allow, events, grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
)
from base.tests.operations_helpers import client_target
from fleet.operations import approvals, services
from fleet.operations.models import Approval, Operation, OutboxEvent
from fleet.tests.approvals_helpers import approve, state
from fleet.tests.operations_helpers import create
from workflows import activities

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_production_code(monkeypatch):
    """These tests are about approval mechanics, not the production code (own tests for that)."""
    monkeypatch.setattr(approvals, "involves_production", lambda operation: False)


URL = "/api/v1/models/operations.operation/"
REASON = "The plan targets the wrong client."


def act(user: Any, op: Any, verb: str, **payload: Any) -> Any:
    return api_as(user).post(f"{URL}{op.pk}/actions/{verb}", payload, format="json")


def requester_and_approver(world: Any) -> tuple[Any, Any]:
    """A developer who asks (and may not approve) and an administrator who decides."""
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)
    return dev, make_admin()


# --- reject ---------------------------------------------------------------------------------


def test_reject_moves_to_rejected_invalidates_open_approvals_and_is_audited(world):
    dev, admin = requester_and_approver(world)
    op = create(dev, [client_target(world.a)], "k")
    assert act(admin, op, "approve", plan_revision=1).status_code == 200
    services.transition(op, "waiting_for_approval")  # a lapsed queue: the approval is still open
    response = act(admin, op, "reject", reason=REASON)
    assert response.status_code == 200, response.content
    assert response.json()["state"] == "rejected"
    assert response.json()["status"] == "Rejected"
    approval = Approval.objects.get()
    assert (approval.invalidated_at is not None, approval.invalidation_reason) == (True, "rejected")
    [event] = events("operation.rejected")
    assert (event.actor, event.detail) == (admin, {"reason": REASON})
    assert event.client_id == world.a.pk


@pytest.mark.parametrize("payload", [{}, {"reason": ""}, {"reason": "   "}, {"reason": "x" * 501}])
def test_reject_needs_a_reason(world, payload):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    assert act(admin, op, "reject", **payload).status_code == 400
    assert state(op) == "waiting_for_approval"


def test_reject_is_refused_without_the_approve_check_and_outside_scope(world):
    dev, admin = requester_and_approver(world)
    outsider = make_user("outsider")
    grant(outsider, "developer", client=world.b)
    op = create(dev, [client_target(world.a)], "k")
    assert act(dev, op, "reject", reason=REASON).status_code == 403  # the requester may not approve
    assert act(outsider, op, "reject", reason=REASON).status_code == 404
    nomfa = make_user_without_two_step("nomfa")
    grant(nomfa, "administrator")
    assert act(nomfa, op, "reject", reason=REASON).status_code == 404
    owner = make_admin("owner")
    sa = account_services.create_service_account(owner, owner, "ci")
    account_services.create_grant(owner, sa, Role.objects.get(key="developer"), scope=world.a)
    assert act(sa, op, "reject", reason=REASON).status_code == 403
    assert state(op) == "waiting_for_approval" and not events("operation.rejected")


def test_reject_works_only_while_waiting_for_approval(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    act(admin, op, "approve", plan_revision=1)  # queued
    assert act(admin, op, "reject", reason=REASON).status_code == 409
    assert state(op) == "queued"


def test_a_rejected_operation_cannot_be_approved(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    assert act(admin, op, "reject", reason=REASON).status_code == 200
    assert approve(admin, op).status_code == 409
    assert not Approval.objects.filter(invalidated_at=None).exists()


def test_an_approval_signal_already_in_the_inbox_is_refused_after_a_reject(world):
    """The race: the approver's signal reached the workflow before the reject landed."""
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    approval = approvals.approve_operation(admin, op, 1)
    services.transition(op, "waiting_for_approval")  # e.g. the approval lapsed in the queue
    assert act(admin, op, "reject", reason=REASON).status_code == 200
    assert (
        cast(Any, activities.load_authority).__wrapped__(str(op.pk), approval.pk, 77)
        == "invalidated"
    )
    assert (
        cast(Any, activities.begin_execution).__wrapped__(str(op.pk), approval.pk, 77)
        == "invalidated"
    )
    assert state(op) == "rejected"
    refused = AuditEvent.objects.filter(action="workflow.signal_rejected")
    assert [e.detail["reason"] for e in refused] == ["invalidated", "invalidated"]


# --- revise ---------------------------------------------------------------------------------


def reject(admin: Any, op: Any) -> None:
    assert act(admin, op, "reject", reason=REASON).status_code == 200


def test_the_requester_revises_a_rejected_plan_back_to_waiting(world):
    dev, admin = requester_and_approver(world)
    op = create(dev, [client_target(world.a)], "k")
    reject(admin, op)
    response = act(dev, op, "revise", arguments={"message": "a better plan"})
    assert response.status_code == 200, response.content
    assert (response.json()["state"], response.json()["plan_revision"]) == (
        "waiting_for_approval",
        2,
    )
    assert act(admin, op, "approve", plan_revision=2).status_code == 200


def test_an_unchanged_plan_from_rejected_is_refused_with_a_reason(world):
    dev, admin = requester_and_approver(world)
    op = create(dev, [client_target(world.a)], "k", message="same")
    reject(admin, op)
    response = act(dev, op, "revise", arguments={"message": "same"})
    assert response.status_code == 409
    assert "same as the one that was rejected" in response.json()["detail"]
    assert "“Cancel operation”" in response.json()["detail"]
    # without arguments: the stored ones
    assert act(dev, op, "revise").json()["detail"] == response.json()["detail"]
    assert state(op) == "rejected" and op.plan_revisions.count() == 1
    assert act(dev, op, "cancel", reason="x").status_code == 200  # what it says he can do


def test_only_the_requester_in_scope_may_revise(world):
    dev, admin = requester_and_approver(world)
    other = make_user("other")
    grant(other, "developer", client=world.a)  # same client, not the requester
    op = create(dev, [client_target(world.a)], "k")
    reject(admin, op)
    for who in (other, admin):
        assert act(who, op, "revise", arguments={"message": "mine now"}).status_code == 403
        assert act(who, op, "revise").status_code == 403
    gone = make_user("gone")
    grant(gone, "developer", client=world.b)
    assert act(gone, op, "revise", arguments={"message": "x"}).status_code == 404
    assert state(op) == "rejected" and op.plan_revisions.count() == 1


# --- cancel ---------------------------------------------------------------------------------


def test_the_requester_cancels_a_rejected_operation_and_the_workflow_is_told(world):
    dev, admin = requester_and_approver(world)
    op = create(dev, [client_target(world.a)], "k")
    reject(admin, op)
    assert act(dev, op, "cancel").status_code == 400  # a reason is required
    response = act(dev, op, "cancel", reason="Not needed any more.")
    assert response.status_code == 200, response.content
    assert response.json()["state"] == "canceled"
    [event] = events("operation.canceled")
    assert (event.actor, event.detail) == (dev, {"reason": "Not needed any more."})
    signal = OutboxEvent.objects.get(kind="cancel_signal")
    start = OutboxEvent.objects.get(kind="start_workflow")
    assert signal.payload == {
        "operation_id": str(op.pk),
        "workflow_id": start.payload["workflow_id"],
    }  # IDs only, and the workflow the start event fixed
    assert state(op) == "canceled"


@pytest.mark.parametrize("before", ["waiting_for_approval", "queued"])
def test_cancel_is_open_before_the_work_starts(world, before):
    dev, _ = requester_and_approver(world)
    op = create(dev, [client_target(world.a)], "k")
    if before == "queued":
        services.transition(op, "queued")
    assert act(dev, op, "cancel", reason="Changed my mind.").status_code == 200


@pytest.mark.parametrize("after", ["running", "needs_attention", "succeeded", "failed"])
def test_cancel_is_refused_once_the_work_has_started_or_ended(world, after):
    dev, _ = requester_and_approver(world)
    op = create(dev, [client_target(world.a)], "k")
    path = {
        "running": ["queued", "running"],
        "needs_attention": ["queued", "running", "needs_attention"],
        "succeeded": ["queued", "running", "verifying", "succeeded"],
        "failed": ["failed"],
    }[after]
    for step in path:
        services.transition(op, step)
    assert act(dev, op, "cancel", reason="Too late.").status_code == 409
    assert state(op) == after and not OutboxEvent.objects.filter(kind="cancel_signal")


def test_only_the_requester_in_scope_may_cancel(world):
    dev, admin = requester_and_approver(world)
    other = make_user("other")
    grant(other, "developer", client=world.a)
    outsider = make_user("outsider")
    grant(outsider, "developer", client=world.b)
    op = create(dev, [client_target(world.a)], "k")
    assert act(other, op, "cancel", reason="Not mine.").status_code == 403
    assert act(admin, op, "cancel", reason="Not mine.").status_code == 403
    assert act(outsider, op, "cancel", reason="Not mine.").status_code == 404
    assert state(op) == "waiting_for_approval" and not OutboxEvent.objects.filter(
        kind="cancel_signal"
    )


# --- close as failed ------------------------------------------------------------------------


def needs_attention(user: Any, world: Any, key: str = "k") -> Any:
    op = create(user, [client_target(world.a)], key)
    for step in ("queued", "running", "needs_attention"):
        services.transition(op, step)
    return op


def test_an_administrator_closes_needs_attention_as_failed_with_a_note(world):
    admin = make_admin()
    op = needs_attention(admin, world)
    assert act(admin, op, "fail").status_code == 400  # the note is required
    assert act(admin, op, "fail", note=" ").status_code == 400
    response = act(admin, op, "fail", note="The host was rebuilt; nothing to keep.")
    assert response.status_code == 200, response.content
    assert response.json()["state"] == "failed"
    [event] = events("operation.failed_by_hand")
    assert (event.actor, event.detail) == (
        admin,
        {"note": "The host was rebuilt; nothing to keep."},
    )


def test_close_as_failed_is_for_administrators_and_needs_attention_only(world):
    admin = make_admin()
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)
    owner_op = needs_attention(dev, world, "k1")
    assert act(dev, owner_op, "fail", note="mine").status_code == 403  # the requester too
    assert state(owner_op) == "needs_attention"
    waiting = create(admin, [client_target(world.a)], "k2")
    assert act(admin, waiting, "fail", note="no").status_code == 409
    nomfa = make_user_without_two_step("nomfa")
    grant(nomfa, "administrator")
    assert act(nomfa, owner_op, "fail", note="x").status_code == 404
    assert not events("operation.failed_by_hand")


def test_there_is_no_way_to_close_by_hand_as_succeeded(world):
    admin = make_admin()
    op = needs_attention(admin, world)
    for verb in ("succeed", "succeeded", "complete", "resolve"):
        assert act(admin, op, verb, note="done").status_code == 404
    for body in ({"state": "succeeded"}, {"outcome": "succeeded"}):
        assert api_as(admin).patch(f"{URL}{op.pk}", body, format="json").status_code == 405
    forged = act(admin, op, "fail", note="ok", state="succeeded")  # a stray field is refused
    assert forged.status_code == 400 and "state" in forged.json()
    assert Operation.objects.get(pk=op.pk).state != "succeeded"
    assert act(admin, op, "fail", note="ok").json()["state"] == "failed"
    assert Operation.objects.get(pk=op.pk).result is None


# --- the actions the server reports --------------------------------------------------------


def verbs(user: Any, op: Any) -> Any:
    return api_as(user).get(f"{URL}{op.pk}").json()["actions"]


def test_actions_report_each_decision_from_the_same_checks(world):
    dev, admin = requester_and_approver(world)
    other = make_user("other")
    grant(other, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")
    mine, approver, bystander = verbs(dev, op), verbs(admin, op), verbs(other, op)
    assert mine["revise"] == {"allowed": True} and mine["cancel"] == {"allowed": True}
    assert mine["reject"]["allowed"] is False and mine["retry"]["allowed"] is False
    assert approver["reject"] == {"allowed": True}
    assert approver["fail"]["allowed"] is False and approver["revise"]["allowed"] is False
    assert not bystander["cancel"]["allowed"] and bystander["cancel"]["reason"]
    reject(admin, op)
    assert verbs(dev, op)["cancel"] == {"allowed": True}
    assert verbs(admin, op)["reject"]["allowed"] is False
    na = needs_attention(admin, world, "k2")
    seen = verbs(admin, na)
    assert seen["fail"] == {"allowed": True} and seen["cancel"]["allowed"] is False
    assert verbs(dev, na)["fail"]["allowed"] is False
    assert verbs(dev, na)["reconcile"]["allowed"] is False


def test_a_rejected_operation_counts_as_attention_for_its_requester_only(world):
    dev, admin = requester_and_approver(world)
    other = make_user("other")
    grant(other, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")

    def kinds(user: Any) -> list[Any]:
        return [r["kind"] for r in api_as(user).get("/api/v1/attention").json()["results"]]

    def count(user: Any) -> Any:
        rows = api_as(user).get("/api/v1/models/tenancy.client/").json()["results"]
        return {r["id"]: r["attention_count"] for r in rows}[world.a.pk]

    before = {u: count(u) for u in (dev, other, admin)}
    assert "rejected_operation" not in kinds(dev)
    reject(admin, op)
    assert (
        "rejected_operation" in kinds(dev) and count(dev) == before[dev]
    )  # waiting becomes rejected
    assert (
        "rejected_operation" not in kinds(other) and count(other) == before[other] - 1
    )  # no longer waiting
    assert "rejected_operation" not in kinds(admin) and count(admin) == before[admin] - 1
    [row] = [
        r
        for r in api_as(dev).get("/api/v1/attention").json()["results"]
        if r["kind"] == "rejected_operation"
    ]
    assert row["route"] == f"/operations/{op.pk}"


def test_the_roles_checked_are_the_ones_the_matrix_says(world):
    allow("developer")  # a developer MAY approve here, so may reject
    assert RoleCapability.objects.filter(role__key="developer").exists()
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)
    op = create(make_admin(), [client_target(world.a)], "k")
    assert act(dev, op, "reject", reason=REASON).status_code == 200
