"""Several services in one operation, through the real dispatcher, Temporal and worker. The
hosts' agent is played by the test: it answers the tasks in the database, as the API does.

`SHISO_RECORD_HISTORIES=1 pytest -k "runs_the_steps_in_order or one_service"` records the replay
fixtures `service_steps.json` and `service_single.json`."""

import uuid
from typing import Any

import pytest

from base.accounts import permission_keys
from base.accounts.models import Role, RoleCapability
from base.tenancy.models import Environment, Project
from base.tests.a5_harness import make_worker, wait_until
from base.tests.outbox_helpers import admin_and_client, committed, dispatch_once, workflow_ids
from base.tests.workflow_helpers import activities_run, outcome, record_history
from fleet.agents.models import AgentTask
from fleet.operations import approvals
from fleet.operations.models import Operation, ResourceLease
from fleet.tests.agents_helpers import make_agent
from fleet.tests.outbox_helpers import workflow_id_of

from .service_control_helpers import host, make_runtime, report, verb_op

pytestmark = pytest.mark.integration
admin_and_client, workflow_ids, make_worker = admin_and_client, workflow_ids, make_worker


THREE = ("a.service", "b.service", "c.service")


def stop_all(
    who: Any, workflow_ids: list[str], units: tuple[str, ...] = THREE
) -> tuple[Operation, str]:
    """A stop of a staging environment with these services, handed to Temporal."""
    admin, client = who
    RoleCapability.objects.get_or_create(
        role=Role.objects.get(key="administrator"), capability=permission_keys.RESTART_SERVICE,
        defaults={"level": "all"},
    )  # fmt: skip
    project = Project.objects.create(client=client, name="P")
    env = Environment.objects.create(project=project, client=client, name="stg", kind="staging")
    server = host()
    make_agent(host=server)
    for unit in units:
        make_runtime(server, unit, [env])
    target = [{"type": "environment", "id": env.pk}]
    operation = verb_op(admin, "stop", target, key=uuid.uuid4().hex)
    workflow_ids.append(workflow_id_of(operation))
    assert dispatch_once().returncode == 0  # the start, then the go-ahead: nothing to approve
    return operation, workflow_ids[-1]


def answer(operation: Operation, step: int, state: str = "succeeded", error: Any = None) -> None:
    tasks = AgentTask.objects.filter(operation=operation, step_id=f"step-{step}")
    wait_until(tasks.exists, f"the task of step {step}", 90)
    report(tasks.get(), state, error)


@committed
def test_the_workflow_runs_the_steps_in_order(admin_and_client, workflow_ids, make_worker):
    operation, workflow_id = stop_all(admin_and_client, workflow_ids)
    make_worker()
    for step in (1, 2, 3):
        answer(operation, step)
    assert outcome(workflow_id) == "succeeded"
    operation.refresh_from_db()
    assert operation.state == "succeeded" and operation.result
    assert len(operation.result["steps"]) == 3
    order = AgentTask.objects.filter(operation=operation).order_by("step_id")
    assert [t.args["unit"] for t in order] == ["c.service", "b.service", "a.service"]
    assert not ResourceLease.objects.filter(released_at=None).exists()
    assert activities_run(workflow_id) == [
        "load_authority", "begin_execution", "run_action",
        "run_agent_task", "run_agent_task", "run_agent_task", "finish",
    ]  # fmt: skip
    record_history(workflow_id, "service_steps")


@committed
def test_an_environment_with_one_service_has_one_step(admin_and_client, workflow_ids, make_worker):
    operation, workflow_id = stop_all(admin_and_client, workflow_ids, ("a.service",))
    make_worker()
    answer(operation, 1)
    assert outcome(workflow_id) == "succeeded"
    operation.refresh_from_db()
    assert operation.result and operation.result["type"] == "core.service.stop"
    record_history(workflow_id, "service_single")


@committed
@pytest.mark.parametrize(
    "state, error, end", [("failed", "execution_error", "failed"),
                          ("rejected", "stale_fence", "needs_attention")]
)  # fmt: skip
def test_a_step_that_does_not_succeed_ends_the_operation(
    admin_and_client, workflow_ids, make_worker, state, error, end
):
    operation, workflow_id = stop_all(admin_and_client, workflow_ids)
    make_worker()
    answer(operation, 1)
    answer(operation, 2, state, error)
    assert outcome(workflow_id) == end
    operation.refresh_from_db()
    assert operation.state == end and operation.result
    assert list(operation.result["steps"]) == ["step-1"]
    assert not AgentTask.objects.filter(operation=operation, step_id="step-3").exists()
    assert ResourceLease.objects.filter(released_at=None).count() == (end == "needs_attention")


@committed
def test_a_worker_killed_between_two_steps_completes_the_same_operation(
    admin_and_client, workflow_ids, make_worker
):
    operation, workflow_id = stop_all(admin_and_client, workflow_ids)
    first = make_worker()
    answer(operation, 1)
    first.stop()
    make_worker()
    answer(operation, 2)
    answer(operation, 3)
    assert outcome(workflow_id) == "succeeded"
    tasks = AgentTask.objects.filter(operation=operation)
    assert sorted(tasks.values_list("step_id", flat=True)) == ["step-1", "step-2", "step-3"]


@committed
def test_an_approval_that_is_needed_only_by_the_start_lets_the_same_operation_run(
    admin_and_client, workflow_ids, make_worker, monkeypatch
):
    operation, workflow_id = stop_all(admin_and_client, workflow_ids)
    Environment.objects.filter(client=admin_and_client[1]).update(kind="production")
    make_worker()
    waiting = Operation.objects.filter(pk=operation.pk, state="waiting_for_approval")
    wait_until(waiting.exists, "the operation to wait for an approval", 90)
    monkeypatch.setattr(approvals, "check_fresh_code", lambda *_: None)
    approvals.approve_operation(admin_and_client[0], operation, 1)
    assert dispatch_once().returncode == 0
    for step in (1, 2, 3):
        answer(operation, step)
    assert outcome(workflow_id) == "succeeded"
