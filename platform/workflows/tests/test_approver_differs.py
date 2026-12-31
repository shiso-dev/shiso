"""The setting "The approver must be someone else" where the work starts: the worker judges it, and
drops the approval it refuses."""

from typing import Any, cast

import pytest
from allauth.mfa.models import Authenticator
from django.utils import timezone

from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.approvals_helpers import URL, events
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.mfa_helpers import add_totp
from base.tests.operations_helpers import client_target, env_target
from base.tests.outbox_helpers import admin_and_client, committed, dispatch_once, workflow_ids
from base.tests.workflow_helpers import outcome, rejections, start_worker, wait_phase, wait_until
from fleet.agents import steps
from fleet.operations import actions, approvals, services
from fleet.operations.models import Approval, Operation, OutboxEvent
from fleet.tests.agents_helpers import make_agent
from fleet.tests.approvals_helpers import approve, state
from fleet.tests.operations_helpers import create
from fleet.tests.outbox_helpers import make_operation, workflow_id_of
from workflows import activities
from workflows.tests.service_control_helpers import make_runtime, verb_op
from workflows.tests.test_service_control_steps import run_step, three_services

pytestmark = pytest.mark.django_db
admin_and_client, workflow_ids = admin_and_client, workflow_ids  # fixtures for pytest to find
start_worker = start_worker

KEY = "fleet.approver_must_differ"
REASON = "approver_is_requester"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture(autouse=True)
def _no_production_code(monkeypatch):
    monkeypatch.setattr(approvals, "involves_production", lambda operation: False)
    monkeypatch.setattr(activities, "close_old_connections", lambda: None)
    from base.runner import errors

    monkeypatch.setattr(errors, "close_old_connections", lambda: None)


def switch(on: bool) -> None:
    row = Setting.objects.get(key=KEY)
    row.value = "true" if on else "false"
    row.save()  # the signal empties this process's cache


def load(op: Operation, approval_id: int) -> str:
    return str(cast(Any, activities.load_authority).__wrapped__(str(op.pk), approval_id, 1))


def begin(op: Operation, approval_id: int) -> str:
    return str(cast(Any, activities.begin_execution).__wrapped__(str(op.pk), approval_id, 1))


def self_approved(world: Any) -> tuple[Any, Operation, Approval]:
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    return admin, op, approvals.approve_operation(admin, op, 1)


def dropped(approval: Approval) -> bool:
    approval.refresh_from_db()
    return (approval.invalidation_reason, approval.invalidated_at is None) == (REASON, False)


def test_s4_the_worker_refuses_a_self_approval_and_the_operation_waits_again(world):
    _, op, approval = self_approved(world)
    switch(True)
    assert load(op, approval.pk) == REASON
    assert state(op) == "waiting_for_approval" and dropped(approval)
    [refused] = events("workflow.signal_rejected")
    assert refused.detail["reason"] == REASON
    [event] = events("approval.invalidated")
    assert event.detail["reason"] == REASON
    # s7: a forged signal naming the dropped approval does nothing
    assert load(op, approval.pk) == begin(op, approval.pk) == "invalidated"
    assert state(op) == "waiting_for_approval"


def test_s5_switched_on_between_the_two_activities(world):
    _, op, approval = self_approved(world)
    assert load(op, approval.pk) == ""
    switch(True)
    assert begin(op, approval.pk) == REASON
    assert state(op) == "waiting_for_approval" and dropped(approval)


def test_t6_after_switching_off_the_requester_approves_afresh(world):
    admin, op, approval = self_approved(world)
    switch(True)
    assert load(op, approval.pk) == REASON
    switch(False)
    again = approvals.approve_operation(admin, op, 1)
    assert again.pk != approval.pk
    assert load(op, again.pk) == begin(op, again.pk) == ""
    assert state(op) == "running"


def test_s9_another_persons_approval_keeps_it_queued_and_runs_it(world):
    _, op, own = self_approved(world)
    theirs = approvals.approve_operation(make_admin("other"), op, 1)
    switch(True)
    assert load(op, own.pk) == REASON
    assert state(op) == "queued" and dropped(own)
    assert load(op, theirs.pk) == begin(op, theirs.pk) == ""
    assert state(op) == "running"


@pytest.mark.parametrize("now", [True, False], ids=["switched on", "switched off"])
def test_s10_the_worker_reads_the_setting_anew(world, now):
    _, op, approval = self_approved(world)
    switch(not now)
    assert settings_value(KEY) is (not now)  # cached
    Setting.objects.filter(key=KEY).update(value="true" if now else "false")
    assert load(op, approval.pk) == (REASON if now else "")


def test_a_late_signal_leaves_running_work_and_its_history_alone(world):
    _, op, approval = self_approved(world)
    assert begin(op, approval.pk) == ""
    switch(True)
    assert load(op, approval.pk) == REASON
    approval.refresh_from_db()
    assert approval.invalidated_at is None and state(op) == "running"


def test_switched_on_after_the_start_the_later_steps_run_and_it_finishes(world, monkeypatch):
    monkeypatch.setattr(approvals, "check_fresh_code", lambda *_: None)
    three_services(world, "A1-prod")
    admin = make_admin()
    op = verb_op(admin, "stop", [env_target(world.envs["A1-prod"])])
    approval = approvals.approve_operation(admin, op, 1)  # its own, while off
    assert begin(op, approval.pk) == ""
    switch(True)
    planned = activities.run_action(str(op.pk))
    assert planned is not None and len(planned["steps"]) == 3
    for step in planned["steps"]:
        run_step(op, step)
    activities.finish(str(op.pk), "succeeded", "")
    assert state(op) == "succeeded"
    approval.refresh_from_db()
    assert approval.invalidated_at is None and approvals.approval_is_valid(approval)


def test_switched_off_between_two_readings_the_refused_approval_is_still_dropped(
    world, monkeypatch
):
    _, op, approval = self_approved(world)
    switch(True)
    judge = approvals.is_own_request

    def judged_then_switched_off(*args: Any) -> bool:
        said = judge(*args)
        Setting.objects.filter(key=KEY).update(value="false")
        forget()
        return said

    monkeypatch.setattr(approvals, "is_own_request", judged_then_switched_off)
    assert load(op, approval.pk) == REASON
    assert state(op) == "waiting_for_approval" and dropped(approval)


def test_t10_an_operation_that_needs_no_approval_runs_as_before(world):
    host = make_agent()[0].host
    make_runtime(host, "odoo-a1.service", [world.envs["A1-stg"]])
    switch(True)
    op = verb_op(make_admin(), "restart", [env_target(world.envs["A1-stg"])])
    assert state(op) == "queued"
    assert load(op, 0) == begin(op, 0) == ""


def both_approved(world: Any) -> tuple[Operation, Approval, Approval]:
    """An agent's operation that another person approved first and its requester after them."""
    agent, _ = make_agent()
    admin = make_admin()
    op, _ = services.create_operation(
        admin,
        action_type="agent.noop_marker",
        action_version=1,
        targets=[{"type": "host", "id": agent.host_id}],
        arguments={"name": "m1"},
        idempotency_key="k",
    )
    theirs = approvals.approve_operation(make_admin("other"), op, 1)
    return op, theirs, approvals.approve_operation(admin, op, 1)


def authority(op: Operation) -> str:
    step = activities.run_action(str(op.pk))
    assert step is not None
    return steps.ensure_task(Operation.objects.get(pk=op.pk), **step).authority_ref


def test_work_begun_on_another_approval_never_names_the_requesters_own(world):
    op, theirs, own = both_approved(world)
    switch(True)
    assert load(op, theirs.pk) == begin(op, theirs.pk) == ""
    assert dropped(own)
    assert len(events("approval.invalidated")) == 1
    assert authority(op) == f"approval:{theirs.pk}"


def test_the_start_drops_nothing_while_off(world):
    op, theirs, own = both_approved(world)
    assert begin(op, theirs.pk) == ""
    own.refresh_from_db()
    assert own.invalidated_at is None and not events("approval.invalidated")


def test_the_start_without_an_approval_drops_nothing(world):
    host = make_agent()[0].host
    make_runtime(host, "odoo-a1.service", [world.envs["A1-stg"]])
    switch(True)
    op = verb_op(make_admin(), "restart", [env_target(world.envs["A1-stg"])])
    own = Approval.objects.create(
        operation=op,
        plan_revision=services.latest_revision(op),
        plan_digest="x",
        approver=op.principal,
    )
    assert begin(op, 0) == ""
    own.refresh_from_db()
    assert own.invalidated_at is None and not events("approval.invalidated")


def test_switched_on_right_after_the_start_was_judged_its_own_approval_stays(world, monkeypatch):
    op, theirs, own = both_approved(world)
    theirs.delete()
    judge = approvals.is_own_request

    def judged_then_switched_on(*args: Any) -> bool:
        said = judge(*args)
        Setting.objects.filter(key=KEY).update(value="true")
        forget()
        return said

    monkeypatch.setattr(approvals, "is_own_request", judged_then_switched_on)
    assert begin(op, own.pk) == ""
    own.refresh_from_db()
    assert own.invalidated_at is None
    assert authority(op) == f"approval:{own.pk}"


def signals(op: Operation) -> list[dict[str, Any]]:
    rows = OutboxEvent.objects.filter(operation=op, kind="approval_signal").order_by("id")
    return [row.payload for row in rows]


def delivered() -> None:
    OutboxEvent.objects.update(delivered_at=timezone.now())


def reset_two_step(user: Any) -> None:
    Authenticator.objects.filter(user=user).delete()


def approved_by_another(world: Any) -> tuple[Any, Any, Operation, Approval]:
    admin, other = make_admin(), make_admin("other")
    op = create(admin, [client_target(world.a)], "k")
    return admin, other, op, approvals.approve_operation(other, op, 1)


def approved_again(user: Any, op: Operation, approval: Approval, before: int) -> None:
    """One more signal for the same approval, and the operation is queued."""
    assert approve(user, op).status_code == 200
    assert [p["approval_id"] for p in signals(op)][before:] == [approval.pk]
    assert state(op) == "queued"


def test_approving_again_after_a_refused_signal_sends_it_once_more_and_only_once(world):
    _, other, op, approval = approved_by_another(world)
    delivered()
    reset_two_step(other)
    assert load(op, approval.pk) == "approver_not_authorised"
    add_totp(other)

    def click() -> Any:
        url = f"{URL}{op.pk}/actions/approve"
        return api_as(other).post(
            url, {"plan_revision": 1}, format="json", HTTP_IDEMPOTENCY_KEY="again"
        )

    assert [click().status_code, click().status_code] == [200, 200]  # a replayed key
    assert approve(other, op).status_code == 200  # a repeated click
    assert [p["approval_id"] for p in signals(op)] == [approval.pk, approval.pk]
    assert Approval.objects.count() == events("approval.granted").count() == 1
    assert load(op, approval.pk) == begin(op, approval.pk) == ""
    # a second delivery after the start changes nothing
    assert load(op, approval.pk) == "state_running" and state(op) == "running"


def test_approving_again_after_a_retry_during_a_reset_queues_and_signals_the_new_run(world):
    admin, other = make_admin(), make_admin("other")
    agent, _ = make_agent()
    op, _ = services.create_operation(
        admin,
        action_type="agent.noop_marker",
        action_version=1,
        targets=[{"type": "host", "id": agent.host_id}],
        arguments={"name": "m1"},
        idempotency_key="k",
    )
    approval = approvals.approve_operation(other, op, 1)
    services.transition(op, "running")
    services.transition(op, "needs_attention")
    reset_two_step(other)
    retried = api_as(admin).post(f"{URL}{op.pk}/actions/retry", {}, format="json")
    assert retried.json()["state"] == "waiting_for_approval", retried.content
    add_totp(other)
    approved_again(other, op, approval, 1)  # the first run's signal was never delivered
    first, second = signals(op)
    assert first["workflow_id"] != second["workflow_id"]


@pytest.mark.parametrize("restored_early", [False, True], ids=["waiting", "queued"])
def test_approving_again_after_both_signals_were_refused(world, restored_early):
    admin, other, op, theirs = approved_by_another(world)
    own = approvals.approve_operation(admin, op, 1)
    delivered()
    reset_two_step(other)
    switch(True)
    if restored_early:
        assert load(op, theirs.pk) == "approver_not_authorised"
        add_totp(other)
        assert load(op, own.pk) == REASON
    else:
        assert load(op, own.pk) == REASON
        assert load(op, theirs.pk) == "approver_not_authorised"
        add_totp(other)
    assert state(op) == ("queued" if restored_early else "waiting_for_approval")
    approved_again(other, op, theirs, 2)
    assert load(op, theirs.pk) == begin(op, theirs.pk) == ""


def test_the_requester_approves_again_after_the_start_without_approval_was_refused(
    world, monkeypatch
):
    host = make_agent()[0].host
    make_runtime(host, "odoo-a1.service", [world.envs["A1-stg"]])
    admin = make_admin()
    op = verb_op(admin, "restart", [env_target(world.envs["A1-stg"])])
    monkeypatch.setattr(approvals, "check_fresh_code", lambda *_: None)
    for module in (approvals, actions):  # its environment became production
        monkeypatch.setattr(module, "needs_approval", lambda *_: True)
    own = approvals.approve_operation(admin, op, 1)
    delivered()
    switch(True)
    assert load(op, 0) == "unknown_approval"
    switch(False)
    assert load(op, own.pk) == "state_waiting_for_approval"
    approved_again(admin, op, own, len(signals(op)))
    assert load(op, own.pk) == begin(op, own.pk) == ""


@pytest.mark.integration
@committed
def test_t9_the_same_run_goes_on_after_a_refused_signal(
    admin_and_client, workflow_ids, start_worker
):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    dispatch_once()
    start_worker()
    wait_phase(workflow_id, "waiting")

    approvals.approve_operation(admin, operation, 1)  # while off; the signal is still to be sent
    switch(True)
    dispatch_once()
    wait_until(lambda: len(rejections()) == 1, "the self-approval to be refused")
    assert rejections()[0].detail["reason"] == REASON
    wait_phase(workflow_id, "waiting")
    assert state(operation) == "waiting_for_approval"

    other = make_admin("other")
    assert approve(other, operation).status_code == 200
    dispatch_once()
    assert outcome(workflow_id) == "succeeded"
    assert AuditEvent.objects.filter(action="workflow.signal_rejected").count() == 1
