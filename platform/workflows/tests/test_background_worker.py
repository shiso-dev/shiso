"""Work nobody waits for has a queue and a worker of its own, so it never takes the place of what a
person started: the operations of the system actor (the automatic scans) go to
`<SHISO_TASK_QUEUE>:background`, which `manage.py run_background_worker` serves. Everything else,
every schedule included, stays on the main queue."""

import json
import os
import subprocess
import sys
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.db import connections

from base import scheduling
from base.accounts.models import User
from base.accounts.services import system_actor
from base.runner import queues, worker
from base.tests.a5_harness import make_worker, wait_until
from base.tests.discovery_workflow_helpers import outputs
from base.tests.environment import PLATFORM_DIR
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import (
    admin_and_client,
    committed,
    dispatch_once,
    run_async,
    temporal,
    workflow_ids,
)
from base.tests.workflow_helpers import outcome, phase
from discovery.models import Scan
from fleet.agents.models import AgentTask
from fleet.operations import approvals, decisions, outbox, services
from fleet.operations.dispatch import Dispatcher
from fleet.operations.models import Operation, OutboxEvent
from fleet.tests.agents_helpers import make_agent, make_host
from fleet.tests.discovery_workflow_helpers import answering
from fleet.tests.outbox_helpers import START, workflow_id_of
from workflows.tests.worker_fakes import FakeClient, FakeWorker, run_serve

admin_and_client, workflow_ids, make_worker = admin_and_client, workflow_ids, make_worker
MAIN = queues.TASK_QUEUE
BACKGROUND = f"{MAIN}:background"


def scan(principal: User, host: Any) -> Operation:
    operation, _ = services.create_operation(
        principal, action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": host.pk}], idempotency_key=uuid.uuid4().hex,
    )  # fmt: skip
    return operation


def echo(principal: User, client: Any) -> Operation:
    operation, _ = services.create_operation(
        principal, action_type="noop.echo", action_version=1, arguments={"message": "hi"},
        targets=[{"type": "client", "id": client.pk}], idempotency_key=uuid.uuid4().hex,
    )  # fmt: skip
    return operation


def start_event(operation: Operation) -> OutboxEvent:
    return OutboxEvent.objects.get(operation=operation, kind=START)


class Recorder:
    def __init__(self) -> None:
        self.queues: list[str] = []

    async def start_workflow(self, *args: Any, **kwargs: Any) -> None:
        self.queues.append(kwargs["task_queue"])


def sent_to(event: OutboxEvent, times: int = 1) -> list[str]:
    """The queues the dispatcher starts the workflow of `event` on, delivered so many times."""
    dispatcher, recorder = Dispatcher(), Recorder()
    dispatcher.client = recorder  # type: ignore[assignment]
    for _ in range(times):
        dispatcher._deliver(event)
    dispatcher.loop.close()
    return recorder.queues


def built(monkeypatch: pytest.MonkeyPatch, client: FakeClient) -> FakeWorker:
    """What `run_background_worker` polls with."""
    monkeypatch.setattr(worker, "serve", worker.serve_background)
    (found,) = run_serve(worker, monkeypatch, client)
    return found


def test_this_run_has_queues_of_its_own():
    """`queues.py` reads the setting once. Loaded before `conftest.py` names the queue of the run,
    it would send the tests to the queue, and the schedules, of whatever SHISO runs beside them."""
    assert MAIN == os.environ["SHISO_TASK_QUEUE"] != "shiso-operations-v1"


# the worker --------------------------------------------------------------------------------------


def test_it_polls_its_own_queue_with_the_work_of_the_main_worker_and_makes_no_schedule(monkeypatch):
    client = FakeClient()
    found = built(monkeypatch, client)
    assert found.kwargs["task_queue"] == BACKGROUND
    assert found.kwargs["workflows"] == worker.WORKFLOWS
    assert found.kwargs["activities"] == worker.ACTIVITIES
    assert client.schedules == {}  # only one process makes them


def test_its_slots_are_the_setting_and_its_connection_pool_holds_one_more(settings, monkeypatch):
    settings.SHISO_WORKER_ACTIVITY_SLOTS = 13
    pool = connections["default"].settings_dict["OPTIONS"]["pool"]
    monkeypatch.setitem(pool, "max_size", 3)
    found = built(monkeypatch, FakeClient())
    assert found.kwargs["max_concurrent_activities"] == 13
    assert found.kwargs["activity_executor"]._max_workers == 13
    assert pool["max_size"] == 14


def test_its_process_loads_no_code_that_hands_out_a_secret():
    """As the main worker: no role's secret reaches it, even when its container holds one."""
    code = (
        "import django; django.setup()\n"
        "from django.core.management import load_command_class\n"
        "load_command_class('base.runner', 'run_background_worker').serve().close()\n"
        "import json, sys; print('LOADED ' + json.dumps(sorted(sys.modules)))\n"
        "sys.stdout.flush(); import os; os._exit(0)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=PLATFORM_DIR, capture_output=True, text=True,
        env=dict(os.environ) | {"DJANGO_SETTINGS_MODULE": "shiso.settings"}, timeout=120,
    )  # fmt: skip
    lines = [x for x in done.stdout.splitlines() if x.startswith("LOADED ")]
    assert lines, done.stderr[-1500:]
    loaded = set(json.loads(lines[0].removeprefix("LOADED ")))
    assert "base.runner.worker" in loaded
    assert not {"base.runner.roles", "base.runner.prune_worker"} & loaded


def test_every_schedule_stays_off_the_background_queue():
    """Alerts are judged every minute: they may not wait behind scans."""
    actions: list[Any] = [worker.build_schedule(job).action for job in scheduling.declared()]
    used = {action.task_queue for action in actions}
    assert used == {MAIN, queues.PRUNE_QUEUE}


# who goes where ----------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_automatic_scan_goes_to_the_background_and_a_persons_scan_to_the_main_queue():
    host = make_host(enrolled=True)
    assert sent_to(start_event(scan(system_actor(), host))) == [BACKGROUND]
    assert sent_to(start_event(scan(make_admin("one"), host))) == [MAIN]


@pytest.mark.django_db
def test_a_second_delivery_and_a_new_attempt_go_to_the_same_queue():
    host = make_host(enrolled=True)
    for principal, queue in ((system_actor(), BACKGROUND), (make_admin("one"), MAIN)):
        operation = scan(principal, host)
        assert sent_to(start_event(operation), times=2) == [queue, queue]
        again = Operation.objects.get(pk=operation.pk)  # as a later request reads it
        assert sent_to(outbox.enqueue_start(again, attempt=2)) == [queue]


@pytest.mark.django_db
def test_the_event_names_the_kind_of_queue_and_a_persons_event_keeps_its_shape():
    """`SHISO_TASK_QUEUE` may change between the event and its delivery."""
    host = make_host(enrolled=True)
    assert start_event(scan(system_actor(), host)).payload["queue"] == "background"
    assert set(start_event(scan(make_admin("one"), host)).payload) == {
        "operation_id", "workflow_id", "workflow_type",
    }  # fmt: skip


@pytest.mark.django_db
def test_an_event_from_before_the_upgrade_goes_where_it_went():
    event = start_event(scan(system_actor(), make_host(enrolled=True)))
    event.payload.pop("queue", None)
    assert sent_to(event) == [MAIN]


# against a real Temporal -------------------------------------------------------------------------


def deliver(operation: Operation, workflow_ids: list[str]) -> str:
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    assert dispatch_once().returncode == 0
    return workflow_id


@committed
@pytest.mark.integration
def test_a_persons_operation_starts_at_once_while_scans_hold_every_background_slot(
    admin_and_client, workflow_ids, make_worker
):
    admin, client = admin_and_client
    slots = {"SHISO_WORKER_ACTIVITY_SLOTS": "2"}
    make_worker(**slots)
    make_worker("run_background_worker", **slots)
    for _ in range(3):  # one more than there are slots; no agent answers their tasks
        operation = scan(system_actor(), make_agent(host=make_host(enrolled=True))[0].host)
        deliver(operation, workflow_ids)
    wait_until(lambda: AgentTask.objects.count() == 2, "two scans to hold both slots", 90)

    agent, _ = make_agent(host=make_host(enrolled=True))
    mine = scan(admin, agent.host)
    deliver(mine, workflow_ids)
    task = wait_until(lambda: AgentTask.objects.filter(operation=mine).first(), "my task", 30)
    assert task.issued_at - start_event(mine).delivered_at < timedelta(seconds=5)

    # the jobs of the timetable (alerts, the lease sweep) run on in the same state
    name = f"test-{uuid.uuid4().hex}"
    workflow_ids.append(name)
    run_async(
        temporal().execute_workflow(
            "PruneWorkflow", args=["monitoring_evaluate", False], id=name, task_queue=MAIN,
            execution_timeout=timedelta(seconds=60),
        )
    )  # fmt: skip
    assert AgentTask.objects.exclude(operation=mine).count() == 2  # both slots were still held


@committed
@pytest.mark.integration
def test_an_approval_and_a_cancel_reach_a_workflow_on_the_background_queue(
    admin_and_client, workflow_ids, make_worker
):
    admin, client = admin_and_client
    make_worker("run_background_worker")
    approved, canceled = echo(system_actor(), client), echo(system_actor(), client)
    first, second = deliver(approved, workflow_ids), deliver(canceled, workflow_ids)
    wait_until(lambda: phase(first) == phase(second) == "waiting", "both to wait", 90)
    approvals.approve_operation(admin, approved, 1)
    decisions.cancel(system_actor(), canceled, "not needed")  # only who asked for it may
    assert dispatch_once().returncode == 0
    assert (outcome(first), outcome(second)) == ("succeeded", "canceled")


@committed
@pytest.mark.integration
def test_a_scan_from_before_the_upgrade_ends_on_the_main_worker(workflow_ids, make_worker):
    agent, _ = make_agent(host=make_host(enrolled=True))
    old = scan(system_actor(), agent.host)
    event = start_event(old)
    event.payload.pop("queue", None)
    event.save()
    make_worker()  # the main worker alone
    with answering(agent, outputs()):
        assert outcome(deliver(old, workflow_ids)) == "succeeded"
    assert Scan.objects.get(operation=old).state == "succeeded"
