"""A long job through the real dispatcher and Temporal, with a worker in this process, which knows
the made-up action. `SHISO_RECORD_HISTORIES=1` records `long_job.json` and
`long_job_canceled.json`."""

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.db import connections
from temporalio.client import Client
from temporalio.worker import Worker

from base.accounts.models import Role, RoleCapability
from base.runner.queues import TASK_QUEUE
from base.tenancy.models import Environment, Project
from base.tests.outbox_helpers import admin_and_client, committed, dispatch_once, workflow_ids
from base.tests.workflow_helpers import activities_run, outcome, record_history, wait_until
from base.view_engine.registry import declarations
from fleet.agents.models import AgentTask
from fleet.operations import decisions
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation, ResourceLease
from fleet.tests.agents_helpers import make_agent
from fleet.tests.outbox_helpers import workflow_id_of
from workflows import activities
from workflows.operation import OperationWorkflow

from .long_job_helpers import KEY, answer, ask_for, done, job_action, started, state, tasks
from .service_control_helpers import host

pytestmark = pytest.mark.integration
admin_and_client, workflow_ids = admin_and_client, workflow_ids


class ThreadWorker:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.over = asyncio.Event()
        self.pool = ThreadPoolExecutor(4)
        self.thread = threading.Thread(target=self.loop.run_until_complete, args=(self.serve(),))
        self.thread.start()

    async def serve(self) -> None:
        client = await Client.connect(
            settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE
        )
        worker = Worker(
            client,
            task_queue=TASK_QUEUE,
            workflows=[OperationWorkflow],
            activities=activities.ALL,
            activity_executor=self.pool,
            graceful_shutdown_timeout=timedelta(0),
        )
        async with worker:
            await self.over.wait()

    def stop(self) -> None:
        if self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.over.set)
            self.thread.join()
            for _ in range(4):
                self.pool.submit(connections.close_all)
            self.pool.shutdown()


@pytest.fixture
def workers(monkeypatch: Any) -> Iterator[list[ThreadWorker]]:
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 2.0)
    made: list[ThreadWorker] = []
    yield made
    for worker in made:
        worker.stop()


def begin(
    who: Any, ids: list[str], monkeypatch: Any, longest: int = 600, **fields: Any
) -> Operation:
    """The job, handed to Temporal."""
    admin, client = who
    RoleCapability.objects.get_or_create(
        role=Role.objects.get(key="administrator"), capability="trigger_backup",
        defaults={"level": "all"},
    )  # fmt: skip
    server = host()
    make_agent(host=server)
    declarations()  # loaded once in a process: before the made-up action, or it stays in the views
    monkeypatch.setitem(ACTIONS, KEY, job_action(server, longest=longest, gap=1, **fields))
    project = Project.objects.create(client=client, name="P")
    env = Environment.objects.create(project=project, client=client, name="prod", kind="production")
    operation = ask_for(admin, env)
    ids.append(workflow_id_of(operation))
    assert dispatch_once().returncode == 0
    return operation


def heard(operation: Operation, kind: str, output: Any) -> None:
    """The agent answers the open task of this kind."""

    def waiting() -> list[AgentTask]:
        return [t for t in tasks(operation, kind) if t.state == "pending"]

    answer(wait_until(waiting, f"a task to {kind}")[-1], output)


@committed
def test_the_job_outlives_a_worker_and_ends_with_its_result(
    admin_and_client, workflow_ids, workers, monkeypatch
):
    operation = begin(admin_and_client, workflow_ids, monkeypatch)
    workers.append(ThreadWorker())
    heard(operation, "start", started())
    heard(operation, "status", state("running", files=1))
    wait_until(lambda: len(tasks(operation, "status")) > 1, "the next question")
    workers[0].stop()  # with a question open
    assert ResourceLease.objects.filter(operation=operation, released_at=None).exists()
    workers.append(ThreadWorker())
    heard(operation, "status", done())
    assert outcome(workflow_ids[0]) == "succeeded"
    operation.refresh_from_db()
    assert operation.state == "succeeded" and operation.result
    assert operation.result["output"]["state"] == "done"
    assert not ResourceLease.objects.filter(released_at=None).exists()
    assert len(tasks(operation, "status")) == 2 and len(tasks(operation, "start")) == 1
    run = activities_run(workflow_ids[0])
    assert run[:5] == ["load_authority", "begin_execution", "run_action", "run_agent_task",
                       "watch_job"]  # fmt: skip
    assert run[-2:] == ["watch_job", "finish"]
    record_history(workflow_ids[0], "long_job")


@committed
def test_a_cancel_reaches_the_job_and_its_end_ends_the_operation(
    admin_and_client, workflow_ids, workers, monkeypatch
):
    operation = begin(admin_and_client, workflow_ids, monkeypatch)
    workers.append(ThreadWorker())
    heard(operation, "start", started())
    decisions.cancel(admin_and_client[0], operation, "it slows Odoo down")
    assert dispatch_once().returncode == 0
    heard(operation, "cancel", {"result": "asked"})
    heard(operation, "status", state("failed", error="cancelled"))
    assert outcome(workflow_ids[0]) == "canceled"
    operation.refresh_from_db()
    assert operation.state == "canceled"
    assert not ResourceLease.objects.filter(released_at=None).exists()
    record_history(workflow_ids[0], "long_job_canceled")


@committed
def test_a_job_nobody_hears_from_waits_for_a_person(
    admin_and_client, workflow_ids, workers, monkeypatch
):
    operation = begin(admin_and_client, workflow_ids, monkeypatch, longest=4)
    workers.append(ThreadWorker())
    heard(operation, "start", started())
    assert outcome(workflow_ids[0]) == "needs_attention"
    operation.refresh_from_db()
    assert operation.state == "needs_attention" and operation.result is None
    assert ResourceLease.objects.filter(operation=operation, released_at=None).exists()
