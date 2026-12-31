"""A job that waits for another one on its server, through the real dispatcher and Temporal.
`SHISO_RECORD_HISTORIES=1` records `long_job_in_turn.json`."""

import time
from datetime import timedelta
from typing import Any

import pytest

from base.tests.outbox_helpers import admin_and_client as admin_and_client
from base.tests.outbox_helpers import committed, dispatch_once
from base.tests.outbox_helpers import workflow_ids as workflow_ids
from base.tests.workflow_helpers import activities_run, outcome, record_history, wait_until
from fleet.agents.models import Host
from fleet.operations import decisions, leases
from fleet.operations.models import Operation, ResourceLease
from fleet.tests.agents_helpers import make_operation

from .long_job_helpers import done, started, tasks
from .test_long_job_workflow import ThreadWorker, begin, heard
from .test_long_job_workflow import workers as workers

pytestmark = pytest.mark.integration
LONGEST = 8  # seconds; the job waits longer than that before it starts


def two(who: Any, ids: list[str], monkeypatch: Any) -> tuple[Operation, Operation]:
    """The job, and another operation that has its turn on the same server."""
    operation = begin(who, ids, monkeypatch, longest=LONGEST, job_memory=lambda op: 1024)
    other = make_operation()
    leases.acquire(other, [f"jobs:{Host.objects.get().pk}"], timedelta(hours=1))
    return operation, other


def asked(workflow_id: str) -> int:
    return activities_run(workflow_id).count("run_action")


@committed
def test_a_job_waits_for_its_turn_and_then_has_its_whole_time(
    admin_and_client, workflow_ids, workers, monkeypatch
):
    operation, other = two(admin_and_client, workflow_ids, monkeypatch)
    began = time.monotonic()
    workers.append(ThreadWorker())
    wait_until(lambda: asked(workflow_ids[0]) > 1, "a second question for its turn")
    assert time.monotonic() - began > LONGEST and not tasks(operation, "start")
    assert not ResourceLease.objects.filter(operation=operation).exists()
    leases.release(other)
    heard(operation, "start", started())
    heard(operation, "status", done())
    assert outcome(workflow_ids[0]) == "succeeded"
    assert tasks(operation, "start")[0].args["memory_mb"] == 1024
    assert asked(workflow_ids[0]) > 1  # three when the second one came before the release
    assert not ResourceLease.objects.filter(released_at=None).exists()
    record_history(workflow_ids[0], "long_job_in_turn")


@committed
def test_a_cancel_ends_the_waiting_at_once(admin_and_client, workflow_ids, workers, monkeypatch):
    operation, _ = two(admin_and_client, workflow_ids, monkeypatch)
    workers.append(ThreadWorker())
    wait_until(lambda: asked(workflow_ids[0]) == 1, "the first question for its turn")
    decisions.cancel(admin_and_client[0], operation, "not tonight")
    assert dispatch_once().returncode == 0
    assert outcome(workflow_ids[0]) == "canceled"
    operation.refresh_from_db()
    assert operation.state == "canceled" and not tasks(operation, "start")
    assert "watch_job" not in activities_run(workflow_ids[0])
