"""U6b1: retry, close-as-failed leases and lease reconcile. The retry table is in decision 0136."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts import services as account_services
from base.tests.approvals_helpers import events, grant
from base.tests.invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
)
from base.tests.u6b1_retry_helpers import UNKNOWN
from fleet.agents.models import AgentTask
from fleet.operations import leases, services
from fleet.operations.models import Approval, OutboxEvent, ResourceFence, ResourceLease

from .agents_helpers import make_agent
from .approvals_helpers import state
from .u6b1_retry_helpers import agent_operation, blocked, stuck, with_task

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/operations.operation/"


def retry(user: Any, operation: Any) -> Any:
    return api_as(user).post(f"{URL}{operation.pk}/actions/retry", {}, format="json")


def starts(operation: Any) -> Any:
    return OutboxEvent.objects.filter(operation=operation, kind="start_workflow").order_by("id")


# --- the table ------------------------------------------------------------------------------


def test_a_step_that_never_ran_is_retried_as_a_new_run_with_the_approval_signalled():
    admin = make_admin()
    agent, _ = make_agent()
    operation = stuck(agent_operation(admin, agent.host))  # no task was ever made
    response = retry(admin, operation)
    assert response.status_code == 200, response.content
    assert response.json()["state"] == "queued"
    first, second = starts(operation)
    assert second.payload["workflow_id"] == first.payload["workflow_id"] + ":attempt-2"
    assert second.payload["attempt"] == 2 and "attempt" not in first.payload
    signal = OutboxEvent.objects.filter(operation=operation, kind="approval_signal").latest("id")
    assert signal.payload["workflow_id"] == second.payload["workflow_id"]  # to the new run
    [event] = events("operation.retried")
    assert (event.actor, event.detail) == (admin, {"attempt": 2, "approval_kept": True})
    assert AgentTask.objects.filter(operation=operation).count() == 0


def test_a_task_flagged_needs_attention_is_never_retried():
    admin = make_admin()
    for reason in ("stale_fence", "interrupted", "no_result", "agent_protocol_unsupported"):
        operation, task = with_task(admin)
        AgentTask.objects.filter(pk=task.pk).update(needs_attention=True, attention_reason=reason)
        stuck(operation)
        response = retry(admin, operation)
        assert response.status_code == 409, reason
        assert UNKNOWN in response.json()["detail"]
        assert state(operation) == "needs_attention" and starts(operation).count() == 1
        assert (
            api_as(admin).get(f"{URL}{operation.pk}").json()["actions"]["retry"]["allowed"] is False
        )
    assert not events("operation.retried")


@pytest.mark.parametrize("final", ["succeeded", "failed", "rejected"])
def test_a_step_with_a_final_word_is_replayed_by_the_same_task(final):
    admin = make_admin()
    operation, task = with_task(admin)
    AgentTask.objects.filter(pk=task.pk).update(state=final)  # the platform missed the word
    stuck(operation)
    assert retry(admin, operation).status_code == 200
    assert AgentTask.objects.filter(operation=operation).count() == 1  # the same task id answers
    assert AgentTask.objects.get(operation=operation).pk == task.pk


def test_a_step_still_inside_its_deadline_is_resumed_and_one_past_it_is_refused():
    admin = make_admin()
    operation, task = with_task(admin)
    AgentTask.objects.filter(pk=task.pk).update(state="started")
    stuck(operation)
    assert retry(admin, operation).status_code == 200
    late, task = with_task(admin)
    expired = timezone.now() - timedelta(hours=1)
    AgentTask.objects.filter(pk=task.pk).update(
        state="started", issued_at=expired - timedelta(hours=1), expires_at=expired
    )
    stuck(late)
    response = retry(admin, late)
    assert response.status_code == 409 and UNKNOWN in response.json()["detail"]


def test_a_task_never_offered_runs_only_while_its_lease_is_live():
    admin = make_admin()
    operation, task = with_task(admin, offered=False)
    stuck(operation)
    assert retry(admin, operation).status_code == 200
    lapsed, task = with_task(admin, offered=False)
    ResourceLease.objects.filter(resource=task.resource, operation=lapsed).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert leases.expire_leases() == 1
    stuck(lapsed)
    response = retry(admin, lapsed)
    assert response.status_code == 409 and "lease" in response.json()["detail"]


def test_no_task_yet_but_a_resource_awaiting_reconciliation_is_refused():
    admin = make_admin()
    agent, _ = make_agent()
    operation = stuck(agent_operation(admin, agent.host))
    ResourceFence.objects.create(resource=f"host:{agent.host.pk}", needs_reconciliation=True)
    response = retry(admin, operation)
    assert response.status_code == 409 and "reconcile" in response.json()["detail"].lower()


# --- approval, authority and the workflow id -------------------------------------------------


def test_a_lapsed_approval_sends_the_retry_back_to_waiting_and_a_new_approval_signals_the_new_run():
    admin = make_admin()
    agent, _ = make_agent()
    operation = stuck(agent_operation(admin, agent.host))
    Approval.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    response = retry(admin, operation)
    assert response.status_code == 200 and response.json()["state"] == "waiting_for_approval"
    assert not OutboxEvent.objects.filter(
        operation=operation, kind="approval_signal", id__gt=starts(operation).last().id
    )  # nothing to signal until somebody approves again
    approved = api_as(admin).post(
        f"{URL}{operation.pk}/actions/approve", {"plan_revision": 1}, format="json"
    )
    assert approved.status_code == 200, approved.content  # no "two start events" error
    signal = OutboxEvent.objects.filter(operation=operation, kind="approval_signal").latest("id")
    assert signal.payload["workflow_id"] == starts(operation).last().payload["workflow_id"]


def test_a_second_retry_is_attempt_three_and_a_retry_needs_the_state_to_be_stuck():
    admin = make_admin()
    agent, _ = make_agent()
    operation = stuck(agent_operation(admin, agent.host))
    assert retry(admin, operation).status_code == 200
    assert retry(admin, operation).status_code == 409  # queued now
    services.transition(operation, "running")
    stuck(operation)
    assert retry(admin, operation).status_code == 200
    assert [e.payload.get("attempt", 1) for e in starts(operation)] == [1, 2, 3]
    assert len({e.payload["workflow_id"] for e in starts(operation)}) == 3


def test_only_an_administrator_may_retry_or_close_even_the_requester():
    admin = make_admin()
    dev = make_user("dev")
    owner = make_admin("owner")
    sa = account_services.create_service_account(owner, owner, "ci")
    agent, _ = make_agent()
    operation = stuck(agent_operation(admin, agent.host))
    grant(dev, "developer")  # installation-wide developer: sees hosts, still no administrator
    for who in (dev, sa):
        assert retry(who, operation).status_code in (403, 404)
        closed = api_as(who).post(f"{URL}{operation.pk}/actions/fail", {"note": "x"}, format="json")
        assert closed.status_code in (403, 404)
    assert state(operation) == "needs_attention" and starts(operation).count() == 1


# --- close as failed and the leases ------------------------------------------------------------


def test_close_as_failed_releases_a_settled_lease_and_keeps_an_unknown_one():
    admin = make_admin()
    settled, task = with_task(admin)
    AgentTask.objects.filter(pk=task.pk).update(state="succeeded")
    stuck(settled)
    unknown, utask = with_task(admin)
    AgentTask.objects.filter(pk=utask.pk).update(needs_attention=True, attention_reason="no_result")
    stuck(unknown)
    for operation in (settled, unknown):
        closed = api_as(admin).post(
            f"{URL}{operation.pk}/actions/fail", {"note": "checked"}, format="json"
        )
        assert closed.status_code == 200, closed.content
    assert ResourceLease.objects.get(operation=settled).released_at is not None
    assert ResourceLease.objects.get(operation=unknown).released_at is None  # expires, then flagged
    assert not ResourceFence.objects.filter(needs_reconciliation=True).exists()  # never reconciled


# --- reconcile -----------------------------------------------------------------------------------


def reconcile(user: Any, resource: Any, **payload: Any) -> Any:
    return api_as(user).post(
        "/api/v1/leases/reconcile", {"resource": resource, **payload}, format="json"
    )


def test_an_administrator_reconciles_a_blocked_resource_with_a_note_and_nothing_else_changes():
    admin = make_admin()
    operation, resource = blocked(admin)
    seen = api_as(admin).get(f"{URL}{operation.pk}").json()
    assert seen["blocked_resources"] == [resource] and seen["actions"]["reconcile"] == {
        "allowed": True
    }
    assert reconcile(admin, resource).status_code == 400  # a note is required
    assert reconcile(admin, resource, note="  ").status_code == 400
    response = reconcile(admin, resource, note="Checked the host by hand.")
    assert response.status_code == 200, response.content
    assert not ResourceFence.objects.get(resource=resource).needs_reconciliation
    assert state(operation) == "needs_attention"  # reconciling is a separate action
    [event] = events("lease.reconciled")
    assert (event.actor, event.detail["note"]) == (admin, "Checked the host by hand.")
    assert reconcile(admin, resource, note="again").status_code == 400  # nothing left to do
    after = api_as(admin).get(f"{URL}{operation.pk}").json()
    assert after["blocked_resources"] == [] and after["actions"]["reconcile"]["allowed"] is False


def test_reconcile_is_refused_for_everyone_but_an_administrator():
    admin = make_admin()
    operation, resource = blocked(admin)
    dev = make_user("dev")
    grant(dev, "developer")
    nomfa = make_user_without_two_step("nomfa")
    grant(nomfa, "administrator")
    for who in (dev, nomfa):
        assert reconcile(who, resource, note="Checked.").status_code == 403
    assert ResourceFence.objects.get(resource=resource).needs_reconciliation
    assert (
        api_as(dev).get(f"{URL}{operation.pk}").status_code == 404
    )  # a host operation is not theirs
