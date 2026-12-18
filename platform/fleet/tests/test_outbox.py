"""P14: transactional outbox and Temporal dispatch.

The first group needs only PostgreSQL. The `integration` group runs the real dispatcher command in
subprocesses against the test database and the real dev Temporal server. No worker runs (P15), so a
started workflow just stays open; every test terminates the workflows it started.

Crash cases are reproduced, not mocked: an event committed with nothing dispatched is the state a
crash between commit and start leaves; a workflow started by the test with the event left
undelivered is the state a lost acknowledgment leaves; SIGKILL is a real kill -9.
"""

import json
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from temporalio.client import WorkflowExecutionStatus
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from base.tests.environment import PLATFORM_DIR
from base.tests.outbox_helpers import admin_and_client as admin_and_client
from base.tests.outbox_helpers import (
    committed,
    dispatch_once,
    dispatcher_env,
    run_async,
    run_ids,
    temporal,
)
from base.tests.outbox_helpers import workflow_ids as workflow_ids
from fleet.operations import approvals, outbox, services
from fleet.operations.dispatch import TASK_QUEUE, WORKFLOW_TYPE
from fleet.operations.models import Approval, Operation, OutboxEvent

from .outbox_helpers import SIGNAL, START, make_operation, workflow_id_of

# --- outbox rows commit with the change (no Temporal) ------------------------------------------


@pytest.mark.django_db
def test_operation_and_start_event_exist_together(admin_and_client):
    operation = make_operation(*admin_and_client)
    (event,) = OutboxEvent.objects.all()
    assert (event.kind, event.operation_id, event.delivered_at, event.attempts) == (
        START,
        operation.pk,
        None,
        0,
    )
    assert event.payload == {
        "operation_id": str(operation.pk),
        "workflow_id": f"operation:{outbox.installation_id()}:{operation.pk}",
        "workflow_type": "OperationWorkflow",
    }


@pytest.mark.django_db
def test_rollback_after_create_operation_leaves_neither_operation_nor_event(admin_and_client):
    admin, target = admin_and_client

    class Boom(Exception):
        pass

    with pytest.raises(Boom), transaction.atomic():
        make_operation(admin, target)
        assert OutboxEvent.objects.count() == 1  # visible inside the transaction...
        raise Boom
    assert (Operation.objects.count(), OutboxEvent.objects.count()) == (0, 0)  # ...gone with it


@pytest.mark.django_db
def test_idempotent_replay_writes_no_second_start_event(admin_and_client):
    admin, target = admin_and_client
    args: dict[str, Any] = {
        "action_type": "noop.echo",
        "action_version": 1,
        "targets": [{"type": "client", "id": target.pk}],
        "arguments": {"message": "hi"},
        "idempotency_key": "same",
    }
    first, created = services.create_operation(admin, **args)
    again, created_again = services.create_operation(admin, **args)
    assert (created, created_again, first.pk == again.pk) == (True, False, True)
    assert OutboxEvent.objects.filter(kind=START).count() == 1


@pytest.mark.django_db
def test_approval_writes_a_signal_event_and_a_replay_or_rollback_writes_none(admin_and_client):
    admin, target = admin_and_client
    operation = make_operation(admin, target)

    class Boom(Exception):
        pass

    with pytest.raises(Boom), transaction.atomic():
        approvals.approve_operation(admin, operation, 1)
        raise Boom
    assert (Approval.objects.count(), OutboxEvent.objects.filter(kind=SIGNAL).count()) == (0, 0)

    approval = approvals.approve_operation(admin, operation, 1)
    approvals.approve_operation(admin, operation, 1)  # same approver again: idempotent
    (event,) = OutboxEvent.objects.filter(kind=SIGNAL)
    assert event.payload == {
        "operation_id": str(operation.pk),
        "approval_id": approval.pk,
        "workflow_id": f"operation:{outbox.installation_id()}:{operation.pk}",
    }


@pytest.mark.django_db
def test_outbox_payloads_carry_ids_only(admin_and_client):
    admin, target = admin_and_client
    approvals.approve_operation(admin, make_operation(admin, target), 1)
    for event in OutboxEvent.objects.all():
        assert "hi" not in json.dumps(event.payload)  # the echo argument never reaches the outbox


@pytest.mark.django_db
def test_installation_id_is_seeded_stable_and_recreated_when_missing():
    first = outbox.installation_id()
    assert outbox.installation_id() == first
    from base.tenancy.models import PartnerInstallation

    PartnerInstallation.objects.all().delete()
    assert outbox.installation_id() != first  # a new singleton; still exactly one row
    assert PartnerInstallation.objects.count() == 1


@pytest.mark.django_db
def test_approval_signal_keeps_the_start_events_workflow_id_if_the_installation_changes(
    admin_and_client,
):
    from base.tenancy.models import PartnerInstallation

    admin, target = admin_and_client
    operation = make_operation(admin, target)
    start = OutboxEvent.objects.get(operation=operation, kind=START)
    PartnerInstallation.objects.all().delete()  # recreated with a new id on next use
    approvals.approve_operation(admin, operation, 1)
    signal = OutboxEvent.objects.get(operation=operation, kind=SIGNAL)
    assert signal.payload["workflow_id"] == start.payload["workflow_id"]


# --- helpers for the Temporal tests --------------------------------------------------------------


def start_like_dispatcher(workflow_id: str, operation_id: str) -> Any:
    return run_async(
        temporal().start_workflow(
            WORKFLOW_TYPE,
            operation_id,
            id=workflow_id,
            task_queue=TASK_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
    )


def describe(workflow_id: str) -> Any:
    return run_async(temporal().get_workflow_handle(workflow_id).describe())


# --- integration: real dispatcher process, real Temporal ----------------------------------------


@pytest.mark.integration
@committed
def test_crash_after_commit_before_start_then_restart_starts_the_workflow_once(
    admin_and_client, workflow_ids
):
    operation = make_operation(*admin_and_client)  # committed; the "dispatcher" never ran
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    assert run_ids(workflow_id, expect=1, wait=1.0) == []

    first = dispatch_once()
    event = OutboxEvent.objects.get(operation=operation)
    assert event.delivered_at is not None and event.attempts == 0, first.stderr
    (run_id,) = run_ids(workflow_id)
    assert describe(workflow_id).status == WorkflowExecutionStatus.RUNNING
    assert describe(workflow_id).workflow_type == WORKFLOW_TYPE

    second = dispatch_once()  # nothing due: no second start
    assert OutboxEvent.objects.get(operation=operation).delivered_at == event.delivered_at
    assert run_ids(workflow_id) == [run_id]
    assert (first.returncode, second.returncode) == (0, 0)


@pytest.mark.integration
@committed
def test_sigkilled_dispatcher_loses_nothing_and_no_workflow_runs_twice(
    admin_and_client, workflow_ids
):
    admin, target = admin_and_client
    operations = [make_operation(admin, target) for _ in range(30)]
    for operation in operations[:5]:
        approvals.approve_operation(admin, operation, 1)
    workflow_ids.extend(workflow_id_of(op) for op in operations)

    proc = subprocess.Popen(
        [sys.executable, "manage.py", "run_dispatcher"],  # long-running mode
        cwd=PLATFORM_DIR,
        env=dispatcher_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not OutboxEvent.objects.filter(delivered_at__isnull=False).exists():
            assert time.monotonic() < deadline and proc.poll() is None, "dispatcher never delivered"
            time.sleep(0.01)
        proc.send_signal(signal.SIGKILL)  # mid-loop: the loop was running when this arrived
    finally:
        proc.kill()
        proc.wait(timeout=30)
    assert proc.returncode == -signal.SIGKILL
    pending_after_kill = OutboxEvent.objects.filter(delivered_at=None).count()

    restarted = dispatch_once()
    assert restarted.returncode == 0, restarted.stderr
    assert OutboxEvent.objects.filter(delivered_at=None).count() == 0
    assert OutboxEvent.objects.count() == 35
    for operation in operations:
        assert len(run_ids(workflow_id_of(operation))) == 1
    print(f"events still pending when the dispatcher was killed: {pending_after_kill}")


@pytest.mark.integration
@committed
def test_lost_acknowledgment_resolves_the_existing_run(admin_and_client, workflow_ids):
    operation = make_operation(*admin_and_client)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    # The dispatcher started the workflow and died before marking the event delivered:
    handle = start_like_dispatcher(workflow_id, str(operation.pk))
    assert OutboxEvent.objects.get(operation=operation).delivered_at is None

    proc = dispatch_once()
    event = OutboxEvent.objects.get(operation=operation)
    assert event.delivered_at is not None and event.note == "", proc.stderr
    assert run_ids(workflow_id) == [handle.result_run_id]  # same run, no duplicate
    assert describe(workflow_id).status == WorkflowExecutionStatus.RUNNING


@pytest.mark.integration
@committed
def test_closed_workflow_id_is_rejected_and_the_event_is_resolved_not_retried(
    admin_and_client, workflow_ids
):
    operation = make_operation(*admin_and_client)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    handle = start_like_dispatcher(workflow_id, str(operation.pk))
    run_async(handle.terminate("simulate a finished run"))

    with pytest.raises(WorkflowAlreadyStartedError):  # the contract itself, without the dispatcher
        start_like_dispatcher(workflow_id, str(operation.pk))

    proc = dispatch_once()
    event = OutboxEvent.objects.get(operation=operation)
    assert event.delivered_at is not None, proc.stderr
    assert event.note.startswith("workflow id already used by a closed run")
    assert event.attempts == 0
    assert run_ids(workflow_id) == [handle.result_run_id]  # still the one original run


@pytest.mark.integration
@committed
def test_approval_signal_reaches_the_running_workflow(admin_and_client, workflow_ids):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    approval = approvals.approve_operation(admin, operation, 1)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)

    proc = dispatch_once()  # start first (lower id), then the signal
    assert OutboxEvent.objects.filter(delivered_at=None).count() == 0, proc.stderr
    signal_event = OutboxEvent.objects.get(kind=SIGNAL)

    history = run_async(temporal().get_workflow_handle(workflow_id).fetch_history())
    signals = [
        e.workflow_execution_signaled_event_attributes
        for e in history.events
        if e.HasField("workflow_execution_signaled_event_attributes")
    ]
    assert [s.signal_name for s in signals] == ["approve"]
    assert json.loads(signals[0].input.payloads[0].data) == {
        "operation_id": str(operation.pk),
        "approval_id": approval.pk,
        "event_id": signal_event.pk,
    }


@pytest.mark.integration
@committed
def test_signal_for_a_closed_workflow_is_resolved_not_retried_forever(
    admin_and_client, workflow_ids
):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    run_async(start_like_dispatcher(workflow_id, str(operation.pk)).terminate("closed"))
    approvals.approve_operation(admin, operation, 1)

    dispatch_once()
    event = OutboxEvent.objects.get(kind=SIGNAL)
    assert event.delivered_at is not None and "closed" in event.note


@pytest.mark.integration
@committed
def test_signal_for_a_workflow_that_does_not_exist_backs_off(admin_and_client):
    admin, target = admin_and_client
    operation = make_operation(admin, target)
    approvals.approve_operation(admin, operation, 1)
    OutboxEvent.objects.filter(kind=START).update(delivered_at=timezone.now())  # never started

    dispatch_once()
    event = OutboxEvent.objects.get(kind=SIGNAL)
    assert event.delivered_at is None and event.attempts == 1
    assert event.last_error.startswith("RPCError")
    assert event.next_attempt_at > timezone.now()


@pytest.mark.integration
@committed
def test_unreachable_temporal_keeps_the_event_with_backoff_and_a_scrubbed_error(
    admin_and_client,
):
    operation = make_operation(*admin_and_client)
    proc = dispatch_once(SHISO_TEMPORAL_ADDRESS="temporal.invalid:7233")
    assert proc.returncode == 0, proc.stderr  # os._exit: no shutdown crash, no failure by exit code
    event = OutboxEvent.objects.get(operation=operation)
    assert event.delivered_at is None and event.attempts == 1
    assert event.last_error and len(event.last_error) <= 300
    assert settings.SECRET_KEY not in event.last_error
    assert str(settings.DATABASES["default"]["PASSWORD"]) not in event.last_error
    assert event.next_attempt_at > timezone.now()

    # Not due yet: a second run leaves it alone and does not bump attempts.
    OutboxEvent.objects.filter(pk=event.pk).update(
        next_attempt_at=timezone.now() + timedelta(hours=1)
    )
    dispatch_once(SHISO_TEMPORAL_ADDRESS="temporal.invalid:7233")
    assert OutboxEvent.objects.get(pk=event.pk).attempts == 1


@pytest.mark.integration
@committed
def test_web_process_creating_and_approving_an_operation_never_loads_temporalio(
    admin_and_client, run_python: Callable[..., subprocess.CompletedProcess[str]]
):
    admin, target = admin_and_client
    code = f"""
import sys, django; django.setup()
from rest_framework.test import APIClient
from base.accounts.models import User
api = APIClient(SERVER_NAME="localhost")
api.force_authenticate(User.objects.get(username={admin.username!r}))
ops = "/api/v1/models/operations.operation/"
made = api.post(ops, {{"action_type": "noop.echo", "action_version": 1,
    "targets": [{{"type": "client", "id": {target.pk}}}], "arguments": {{"message": "hi"}}}},
    format="json", HTTP_IDEMPOTENCY_KEY="web-1")
ok = api.post(ops + made.json()["id"] + "/actions/approve", {{"plan_revision": 1}},
    format="json")
print(made.status_code, ok.status_code, "temporalio" in sys.modules)
"""
    env = dispatcher_env()
    proc = run_python(
        code,
        SHISO_DB_HOST=env["SHISO_DB_HOST"],
        SHISO_DB_PORT=env.get("SHISO_DB_PORT", "5432"),
        SHISO_DB_NAME=env["SHISO_DB_NAME"],
        SHISO_DB_USER=env["SHISO_DB_USER"],
        SHISO_DB_PASSWORD=env["SHISO_DB_PASSWORD"],
        DJANGO_SETTINGS_MODULE="tests.settings_actions",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines()[-1] == "202 200 False"
    assert OutboxEvent.objects.count() == 2  # the web process wrote both events, sent nothing


@pytest.mark.integration
@committed
def test_sigterm_stops_the_long_running_dispatcher_cleanly_after_delivering(
    admin_and_client, workflow_ids
):
    operation = make_operation(*admin_and_client)
    workflow_ids.append(workflow_id_of(operation))
    proc = subprocess.Popen(
        [sys.executable, "manage.py", "run_dispatcher"],
        cwd=PLATFORM_DIR,
        env=dispatcher_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not OutboxEvent.objects.filter(delivered_at__isnull=False).exists():
            assert time.monotonic() < deadline and proc.poll() is None, "dispatcher never delivered"
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0  # left its loop and ended through os._exit(0)
    finally:
        proc.kill()
    assert len(run_ids(workflow_id_of(operation))) == 1


def test_backoff_grows_then_stays_capped_even_for_enormous_attempt_counts():
    from fleet.operations.dispatch import MAX_BACKOFF, backoff

    assert backoff(1) <= timedelta(seconds=2)
    assert backoff(4) >= timedelta(seconds=8)
    for attempts in (9, 10, 1023, 1024, 5000):  # 2.0 ** 1024 would raise OverflowError
        assert (
            timedelta(seconds=MAX_BACKOFF / 2)
            <= backoff(attempts)
            <= timedelta(seconds=MAX_BACKOFF)
        )
