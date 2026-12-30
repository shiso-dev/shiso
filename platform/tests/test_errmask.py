"""Every stored or shown text of an exception is masked first and cut second (decision 0132): the
audit log, a scan's reason, the operation's page and Temporal's history."""

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from temporalio import activity
from temporalio.api.failure.v1 import Failure
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from base.audit.models import AuditEvent
from base.backup_storage import services as backup_services
from base.backup_storage.connection import StorageError
from base.runner import prune_activities, prune_worker, roles
from base.runner import worker as main_worker
from base.runner.errors import _db, _non_retryable
from base.runner.names import NON_RETRYABLE
from base.runner.prune import PruneWorkflow
from base.tests.backup_storage_helpers import names, storage  # noqa: F401
from base.tests.outbox_helpers import committed
from base.tests.test_backup_storage_protection import main  # noqa: F401
from base.tests.test_backup_storage_unseen import proven
from discovery import rescan, scans
from discovery.models import Scan
from discovery.tests.test_system_actor_rescan import due_now, live_adopted_host
from fleet.agents import job_watch, steps
from fleet.agents.models import AgentTask
from fleet.agents.steps import Verdict
from fleet.operations import services
from fleet.operations.models import Operation
from fleet.operations.read_api import OperationDetailSerializer
from fleet.tests.agents_helpers import make_agent, make_host, make_operation, make_task
from workflows import activities
from workflows.operation import MAX_REASON

# built at run time, so that no scanner takes them for real
PASSWORD, BEARER, TOKEN, ROW = (
    "fakepw" + "z" * 14,
    "fakebearer" + "y" * 8,
    "shiso_" + "0" * 8 + "_" + "F" * 24,
    "fakerowvalue" + "w" * 4,
)
SECRETS = (PASSWORD, BEARER, TOKEN, ROW)
HARMLESS = "operation is queued, not running"
DSN = f"postgres://app:{PASSWORD}@db/shiso"
LEAKY = f"{HARMLESS}; {DSN} Bearer {BEARER} {TOKEN}\nDETAIL:  Key (email)=({ROW}) already exists."


def clean(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text
    assert HARMLESS in text


def detail_of(action: str) -> str:
    return str(AuditEvent.objects.get(action=action).detail["reason"])


def running() -> Operation:
    operation = make_operation()
    Operation.objects.filter(pk=operation.pk).update(state=Operation.State.RUNNING)
    operation.refresh_from_db()
    return operation


@committed
def test_a_failed_command_in_the_audit_log(monkeypatch):
    job = SimpleNamespace(id="x", failed_action="schedule.command_failed")
    monkeypatch.setattr(prune_activities, "_declared", lambda command: job)

    def run(job: Any) -> str:
        raise RuntimeError(LEAKY)

    with pytest.raises(RuntimeError):
        prune_activities._recorded("x", run)
    clean(detail_of("schedule.command_failed"))


def _scan(reason: str) -> list[str]:
    operation = make_operation()
    Scan.objects.create(operation=operation, host=make_host())
    scans.finish_scan(operation, reason)
    return [Scan.objects.get(operation=operation).reason, detail_of("discovery.scan_failed")]


def _attention(reason: str) -> list[str]:
    with transaction.atomic():
        activities._needs_attention(running(), reason)
    return [detail_of("operation.needs_attention")]


def _finish(reason: str) -> list[str]:
    activities.finish(str(running().pk), "failed", reason)
    return [detail_of("operation.failed")]


PLACES = [(_scan, scans.MAX_REASON), (_attention, MAX_REASON), (_finish, MAX_REASON)]


@committed
@pytest.mark.parametrize(("store", "limit"), PLACES)
def test_a_stored_reason(store, limit):
    for text in store(LEAKY):
        clean(text)


@committed
@pytest.mark.parametrize(("store", "limit"), PLACES)
def test_a_secret_across_the_limit_leaves_no_half(store, limit):
    for text in store("a" * (limit - 25) + " " + DSN):
        assert "fakepw" not in text
        assert len(text) <= limit


@committed
@pytest.mark.parametrize("store", [_scan, _attention, _finish])
def test_a_harmless_reason_stays_word_for_word(store):
    assert set(store(HARMLESS)) == {HARMLESS}


@committed
@pytest.mark.parametrize(
    ("reason", "secret"),
    [
        (f"u://a:{PASSWORD[:12]}@h", PASSWORD[:12]),
        (f"Bearer {BEARER}", BEARER),
        (f"password={PASSWORD}", PASSWORD),
        ("stale_fence", ""),
    ],
)
def test_the_reason_shown_on_an_operation(monkeypatch, reason, secret):
    agent, _ = make_agent()
    operation = make_operation()
    task = make_task(agent, operation=operation)
    AgentTask.objects.filter(pk=task.pk).update(needs_attention=True, attention_reason=reason)
    monkeypatch.setattr(OperationDetailSerializer, "log_level", lambda self, obj: "full")
    (step,) = OperationDetailSerializer().get_steps(operation)
    if secret:
        assert secret not in step["attention_reason"]
    else:
        assert step["attention_reason"] == reason


@committed
def test_a_refusal_of_an_activity_is_masked_and_stays_non_retryable():
    @_db
    def refuse() -> None:
        raise ValidationError(LEAKY)

    with pytest.raises(ApplicationError) as failed:
        refuse()
    assert (failed.value.type, failed.value.non_retryable) == (NON_RETRYABLE, True)
    clean(str(failed.value))


@_db
def _wrapped() -> None:
    raise ValidationError(LEAKY)


def _reraised() -> None:
    try:
        raise OperationalError(LEAKY)
    except OperationalError as exc:
        raise _non_retryable(str(exc)) from exc


def _unexpected() -> None:  # Temporal tries it again, and keeps what each attempt said
    raise OperationalError(LEAKY)


def _while_handling() -> None:  # no `from`: Python still hands the first error along
    try:
        raise OperationalError(LEAKY)
    except OperationalError:
        raise _non_retryable(HARMLESS)  # noqa: B904


FAILING = {f.__name__: f for f in (_wrapped, _reraised, _unexpected, _while_handling)}


@activity.defn(name="run_prune")
def _failing(command: str, special: bool) -> str:
    FAILING[command]()
    return ""


async def _history_of(kind: str) -> str:
    """What Temporal keeps of a run in the main worker's own client."""
    client = await main_worker._connect()
    queue = f"errmask-{uuid.uuid4().hex}"
    with ThreadPoolExecutor(2) as pool:
        async with Worker(
            client,
            task_queue=queue,
            workflows=[PruneWorkflow],
            activities=[_failing],
            activity_executor=pool,
        ):
            run = await client.start_workflow(
                PruneWorkflow.run, args=[kind, False], id=queue, task_queue=queue
            )
            with pytest.raises(WorkflowFailureError):
                await run.result()
            return "".join(str(event) for event in (await run.fetch_history()).events)


@pytest.mark.integration
@pytest.mark.parametrize("kind", list(FAILING))
def test_temporal_keeps_no_secret_of_a_failed_activity(kind):
    history = asyncio.run(_history_of(kind))
    assert "stack_trace" in history
    clean(history)


def test_the_prune_worker_masks_too(monkeypatch):
    given: dict[str, Any] = {}

    async def connect(*args: Any, **kwargs: Any) -> None:
        given.update(kwargs)
        raise ConnectionError

    monkeypatch.setattr(roles, "check", lambda: None)
    monkeypatch.setattr(Client, "connect", connect)
    with pytest.raises(ConnectionError):
        asyncio.run(prune_worker.serve())
    converter = given["data_converter"]
    failure = Failure()
    converter.failure_converter.to_failure(
        OperationalError(LEAKY), converter.payload_converter, failure
    )
    clean(str(failure))


def _settled_step(monkeypatch: Any, reason: str) -> str:
    """What `run_agent_task` hands to the workflow for a step that ends with `reason`."""
    task = SimpleNamespace(type="host.facts")
    monkeypatch.setattr(activities, "_is_called_off", lambda *args: False)
    monkeypatch.setattr(steps, "ensure_task", lambda *args, **kwargs: task)
    monkeypatch.setattr(activities, "_settled", lambda task: Verdict("failed", reason))
    monkeypatch.setattr(steps, "watch_of", lambda *args: None)
    monkeypatch.setattr(steps, "has_jobs", lambda operation: True)
    pk = str(running().pk)
    return activities.run_agent_task(pk, "step-1", "host.facts", {}, "host:1", 1)["reason"]


def _heard_end(monkeypatch: Any, reason: str) -> str:
    """What `watch_job` hands to the workflow for a job that ended with `reason`."""
    end = SimpleNamespace(task=None, verdict=Verdict("failed", reason))
    monkeypatch.setattr(job_watch, "ask", lambda *args: None)
    monkeypatch.setattr(job_watch, "end_of", lambda *args: end)
    monkeypatch.setattr(activities, "_record_result", lambda *args: "")
    return activities.watch_job(str(running().pk), "step-1", False)["reason"]


@committed
@pytest.mark.parametrize("returned", [_settled_step, _heard_end])
def test_a_returned_reason_is_masked_before_the_workflow_cuts_it(monkeypatch, returned):
    clean(returned(monkeypatch, LEAKY))
    across = returned(monkeypatch, "a" * (MAX_REASON - 25) + " " + DSN)
    assert "fakepw" not in across[:MAX_REASON]


@committed
@pytest.mark.parametrize("returned", [_settled_step, _heard_end])
@pytest.mark.parametrize(
    "words", ["stale_fence", "expired: the agent never asked for the task", HARMLESS]
)
def test_a_returned_code_or_sentence_stays_word_for_word(monkeypatch, returned, words):
    assert returned(monkeypatch, words) == words


@pytest.mark.django_db
def test_a_scan_that_cannot_be_started_in_the_audit_log(monkeypatch):
    live_adopted_host()

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise ValidationError(LEAKY)

    monkeypatch.setattr(services, "create_operation", refuse)
    rescan.start_rescans(at=due_now())
    clean(detail_of("rescan.host_failed"))


@pytest.mark.django_db
@pytest.mark.parametrize("why", [LEAKY, "a" * (300 - 65) + " " + DSN], ids=["whole", "cut"])
def test_the_reason_a_protection_ended(main, storage, monkeypatch, why):  # noqa: F811
    proven(main, storage, 8)

    def refuse(destination: Any) -> str:
        raise StorageError(why)

    monkeypatch.setattr(backup_services, "_look", refuse)
    backup_services.look_again()
    main.refresh_from_db()
    assert main.protection == "changeable" and len(main.protection_reason) <= 300
    assert "fakepw" not in main.protection_reason
    if why == LEAKY:
        clean(main.protection_reason)
