"""P15: OperationWorkflow against real PostgreSQL, the real dev Temporal and real worker processes.

Workers are `manage.py run_worker` subprocesses (as in production) and are judged by workflow and
database state, never by exit code (the native runtime can SIGSEGV at shutdown). The dispatcher is
the real `run_dispatcher --once`. Every test terminates the workflows it started and kills its
workers. `SHISO_RECORD_HISTORIES=1` rewrites the replay fixtures from these runs.
"""

import os
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant
from base.tests.outbox_helpers import admin_and_client as admin_and_client
from base.tests.outbox_helpers import committed as committed
from base.tests.outbox_helpers import dispatch_once as dispatch_once
from base.tests.outbox_helpers import run_async as run_async
from base.tests.outbox_helpers import run_ids as run_ids
from base.tests.outbox_helpers import temporal as temporal
from base.tests.outbox_helpers import workflow_ids as workflow_ids
from base.tests.workflow_helpers import (
    FULL_RUN,
    activities_run,
    outcome,
    phase,
    record_history,
    rejections,
    wait_phase,
    wait_until,
)
from base.tests.workflow_helpers import start_worker as start_worker
from fleet.operations import approvals
from fleet.operations.models import Operation, OutboxEvent

from .outbox_helpers import SIGNAL, make_operation, workflow_id_of

pytestmark = pytest.mark.integration


def forge(workflow_id: str, operation_id: str, approval_id: Any, event_id: int) -> None:
    """A signal sent straight to Temporal, bypassing the platform API and its outbox."""
    message = {"operation_id": operation_id, "approval_id": approval_id, "event_id": event_id}
    run_async(temporal().get_workflow_handle(workflow_id).signal("approve", message))


def assert_ran_once(
    operation: Operation, workflow_id: str, message: str = "hi", rejected: int = 0
) -> None:
    operation.refresh_from_db()
    assert (operation.state, operation.result) == ("succeeded", {"echo": message})
    # a rejected signal costs one load_authority each; every later step runs exactly once
    assert activities_run(workflow_id) == ["load_authority"] * rejected + FULL_RUN
    assert len(run_ids(workflow_id)) == 1


@committed
def test_worker_killed_while_waiting_then_a_new_worker_completes_it_once(
    admin_and_client, workflow_ids, start_worker
):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    assert dispatch_once().returncode == 0

    first = start_worker()
    wait_phase(workflow_id, "waiting")
    first.kill()  # SIGKILL: no graceful shutdown, the workflow's cached state is simply gone
    first.wait(timeout=30)
    assert activities_run(workflow_id) == []
    start_worker()

    approvals.approve_operation(admin, operation, 1)
    dispatch_once()  # delivers the approval signal
    assert outcome(workflow_id) == "succeeded"
    assert_ran_once(operation, workflow_id)
    assert rejections() == []
    record_history(workflow_id, "happy_path")


@committed
def test_forged_and_stale_signals_leave_it_waiting_and_are_audited(
    admin_and_client, workflow_ids, start_worker
):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    dispatch_once()
    start_worker()
    wait_phase(workflow_id, "waiting")

    def untouched() -> None:
        operation.refresh_from_db()
        assert (operation.state, operation.result) == ("waiting_for_approval", None)
        assert activities_run(workflow_id).count("begin_execution") == 0
        assert phase(workflow_id) == "waiting"

    # 1. an approval id that does not exist
    forge(workflow_id, str(operation.pk), 999_999, 900_001)
    wait_until(lambda: len(rejections()) == 1, "first rejection")
    first = rejections()[0]
    assert (first.outcome, first.detail["reason"]) == ("denied", "unknown_approval")
    assert (first.target_type, first.target_id) == ("operations.operation", str(operation.pk))
    assert first.client_id == target.pk and first.actor_id is None
    untouched()

    # 2. a real approval, but of another operation
    other = make_operation(admin, target)
    foreign = approvals.approve_operation(admin, other, 1)
    OutboxEvent.objects.filter(operation=other).update(delivered_at=timezone.now())
    forge(workflow_id, str(operation.pk), foreign.pk, 900_002)
    wait_until(lambda: len(rejections()) == 2, "second rejection")
    assert rejections()[1].detail["reason"] == "unknown_approval"
    untouched()

    # 3. a genuine signal for an approval that a plan revision invalidated before it was handled
    stale = approvals.approve_operation(admin, operation, 1)
    approvals.revise_plan(admin, operation, {"message": "revised"})
    dispatch_once()  # the platform's own signal, now stale
    wait_until(lambda: len(rejections()) == 3, "third rejection")
    assert rejections()[2].detail["reason"] == "invalidated"
    assert rejections()[2].detail["approval_id"] == stale.pk
    untouched()

    # 4. a valid approval of the latest revision still completes it, with the revised plan
    approvals.approve_operation(admin, operation, 2)
    dispatch_once()
    assert outcome(workflow_id) == "succeeded"
    assert_ran_once(operation, workflow_id, "revised", rejected=3)
    assert len(rejections()) == 3
    record_history(workflow_id, "rejected_then_approved")


@committed
def test_an_approval_that_lapsed_before_execution_does_not_run(
    admin_and_client, workflow_ids, start_worker
):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    approvals.approve_operation(admin, operation, 1)
    Grant.objects.filter(user=admin).delete()  # the approver loses authority before it runs
    start_worker()
    dispatch_once()  # start, then the signal for the now-lapsed approval

    wait_until(lambda: len(rejections()) == 1, "rejection")
    assert rejections()[0].detail["reason"] == "approver_not_authorised"
    wait_phase(workflow_id, "waiting")
    operation.refresh_from_db()
    assert (operation.state, operation.result) == ("queued", None)
    assert activities_run(workflow_id) == ["load_authority"]


@committed
def test_the_same_signal_delivered_twice_executes_once(
    admin_and_client, workflow_ids, start_worker
):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    approval = approvals.approve_operation(admin, operation, 1)
    dispatch_once()  # start + signal; no worker yet, so both just sit in the history
    event = OutboxEvent.objects.get(kind=SIGNAL)
    forge(workflow_id, str(operation.pk), approval.pk, event.pk)  # a duplicate delivery

    start_worker()
    assert outcome(workflow_id) == "succeeded"
    assert_ran_once(operation, workflow_id)
    assert rejections() == []
    handle = temporal().get_workflow_handle(workflow_id)
    signals = [
        e
        for e in run_async(handle.fetch_history()).events
        if e.HasField("workflow_execution_signaled_event_attributes")
    ]
    assert len(signals) == 2  # both arrived; the workflow ignored the second


@pytest.mark.skipif(
    not os.environ.get("SHISO_P15_TEMPORAL_RESTART"),
    reason="manual: needs `docker compose restart temporal` from the host (docs/evidence/P15.md)",
)
@committed
def test_manual_temporal_restarted_while_waiting(admin_and_client, workflow_ids, start_worker):
    """Stage 1 writes /tmp/p15-waiting; restart Temporal, then `touch /tmp/p15-go` to continue."""
    waiting, go = Path("/tmp/p15-waiting"), Path("/tmp/p15-go")
    waiting.unlink(missing_ok=True)
    go.unlink(missing_ok=True)
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    assert dispatch_once().returncode == 0
    start_worker()
    wait_phase(workflow_id, "waiting")
    waiting.write_text(workflow_id)

    wait_until(go.exists, "/tmp/p15-go (restart Temporal first)", timeout=900)
    wait_phase(workflow_id, "waiting")  # the same workflow, still waiting after the restart
    approvals.approve_operation(admin, operation, 1)
    wait_until(  # the first attempts may fail while Temporal is coming back; backoff retries
        lambda: dispatch_once() and not OutboxEvent.objects.filter(delivered_at=None).exists(),
        "outbox delivery",
        timeout=300,
    )
    assert outcome(workflow_id) == "succeeded"
    assert_ran_once(operation, workflow_id)
    print(f"completed once after the Temporal restart: {workflow_id}")
