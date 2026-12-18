"""U6b1 on the real chain (dispatcher, Temporal, worker, Go agent): reject then revise then
approve, cancel ends the workflow, a forged cancel changes nothing, a retry replays a finished
step without running it again, and a retry of an unknown outcome is refused."""

from typing import Any, cast

import pytest

from base.audit.models import AuditEvent
from base.tests.a5_harness import make_worker, platform, wait_until
from base.tests.outbox_helpers import admin_and_client, committed, dispatch_once, workflow_ids
from base.tests.workflow_helpers import activities_run, outcome, phase, start_worker, wait_phase
from fleet.agents import operation_recovery as recovery
from fleet.agents.models import AgentTask
from fleet.operations import approvals, decisions, services
from fleet.operations.models import Operation, OutboxEvent

from .a5_harness import make_agent
from .a5_workflow_helpers import start_agent_operation, the_task
from .operations_helpers import set_state
from .outbox_helpers import make_operation

pytestmark = pytest.mark.integration
admin_and_client, workflow_ids = admin_and_client, workflow_ids  # fixtures for pytest to find
make_agent, make_worker, platform, start_worker = make_agent, make_worker, platform, start_worker


def latest_workflow_id(operation: Operation) -> str:
    return str(
        OutboxEvent.objects.filter(operation=operation, kind="start_workflow")
        .latest("id")
        .payload["workflow_id"]
    )


def send_cancel_signal(workflow_id: str, operation: Operation) -> None:
    from base.tests.outbox_helpers import run_async, temporal  # noqa: PLC0415

    handle = temporal().get_workflow_handle(workflow_id)
    run_async(handle.signal("cancel_operation", {"operation_id": str(operation.pk)}))


@committed
def test_reject_then_revise_then_approve_runs_once(admin_and_client, workflow_ids, start_worker):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = latest_workflow_id(operation)
    workflow_ids.append(workflow_id)
    dispatch_once()
    start_worker()
    wait_phase(workflow_id, "waiting")

    approval = approvals.approve_operation(admin, operation, 1)
    services.transition(operation, "waiting_for_approval")  # the signal below will be stale
    decisions.reject(admin, operation, "Wrong message.")
    dispatch_once()  # the platform's own approval signal reaches the workflow after the reject
    wait_until(
        lambda: AuditEvent.objects.filter(action="workflow.signal_rejected").exists(),
        "the stale signal to be refused",
    )
    assert phase(workflow_id) == "waiting"
    operation.refresh_from_db()
    assert operation.state == "rejected" and approval.pk

    approvals.revise_plan(admin, operation, {"message": "right message"})
    operation.refresh_from_db()
    assert operation.state == "waiting_for_approval"
    approvals.approve_operation(admin, operation, 2)
    dispatch_once()
    assert outcome(workflow_id) == "succeeded"
    operation.refresh_from_db()
    assert (operation.state, operation.result) == ("succeeded", {"echo": "right message"})
    assert activities_run(workflow_id).count("begin_execution") == 1


@committed
def test_cancel_ends_the_workflow_and_a_forged_cancel_changes_nothing(
    admin_and_client, workflow_ids, start_worker
):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = latest_workflow_id(operation)
    workflow_ids.append(workflow_id)
    dispatch_once()
    start_worker()
    wait_phase(workflow_id, "waiting")

    send_cancel_signal(workflow_id, operation)  # forged: the database says waiting
    wait_until(lambda: "confirm_canceled" in activities_run(workflow_id), "the check")
    wait_phase(workflow_id, "waiting")
    operation.refresh_from_db()
    assert operation.state == "waiting_for_approval"

    decisions.cancel(admin, operation, "Not needed.")  # the real one, through the outbox
    dispatch_once()
    assert outcome(workflow_id) == "canceled"
    operation.refresh_from_db()
    assert (operation.state, operation.result) == ("canceled", None)
    assert activities_run(workflow_id) == ["confirm_canceled", "confirm_canceled"]


def fabricate_attention(operation: Operation) -> None:
    """A finished step the platform never recorded as success: back to needs attention."""
    set_state(Operation.objects.filter(pk=operation.pk), "needs_attention", result=None)


@committed
def test_a_retry_replays_a_finished_step_without_running_it_again(
    admin_and_client, workflow_ids, make_agent, make_worker
):
    admin, client = admin_and_client
    agent = make_agent()
    agent.start()
    make_worker()
    operation, first_id = start_agent_operation(admin, client, agent, workflow_ids)
    assert outcome(first_id) == "succeeded"
    task = the_task(operation)
    assert len(agent.runs("m1")) == 1
    fabricate_attention(operation)

    recovery.retry_operation(admin, operation)
    second_id = latest_workflow_id(operation)
    assert second_id == first_id + ":attempt-2"
    workflow_ids.append(second_id)
    assert dispatch_once().returncode == 0  # the new run's start, then the approval signal
    assert outcome(second_id) == "succeeded"

    operation.refresh_from_db()
    assert operation.state == "succeeded" and cast(dict[str, Any], operation.result)[
        "task_id"
    ] == str(task.pk)
    assert AgentTask.objects.filter(operation=operation).count() == 1  # the same task id answered
    assert len(agent.runs("m1")) == 1 and agent.marker("m1") == str(task.pk)  # nothing ran again
    assert activities_run(second_id) == [
        "load_authority", "begin_execution", "run_action", "run_agent_task", "finish",
    ]  # fmt: skip


@committed
def test_a_retry_of_an_unknown_outcome_is_refused_and_close_as_failed_ends_it(
    admin_and_client, workflow_ids, make_agent, make_worker
):
    admin, client = admin_and_client
    agent = make_agent()
    agent.start()
    make_worker()
    operation, workflow_id = start_agent_operation(
        admin, client, agent, workflow_ids, sleep_ms=100_000
    )
    wait_until(
        lambda: AgentTask.objects.filter(operation=operation, results__state="started").exists(),
        "the effect to start on the host",
        120.0,
    )
    agent.kill9()  # the effect began and the process died: nobody can say what happened
    agent.start()
    assert outcome(workflow_id) == "needs_attention"
    operation.refresh_from_db()
    assert operation.state == "needs_attention"

    with pytest.raises(approvals.OperationConflict, match="will not be run again"):
        recovery.retry_operation(admin, operation)
    assert OutboxEvent.objects.filter(operation=operation, kind="start_workflow").count() == 1
    assert len(agent.runs("m1")) == 1  # still the one run; the retry never reached the agent

    recovery.fail_by_hand(admin, operation, "The host was rebuilt.")
    operation.refresh_from_db()
    assert operation.state == "failed" and operation.result is None
    assert AuditEvent.objects.filter(action="operation.failed_by_hand").count() == 1
