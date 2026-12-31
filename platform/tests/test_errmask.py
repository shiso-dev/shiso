"""Every stored or shown text of an exception is masked first and cut second (decision 0132): the
audit log, a scan's reason, the operation's page and Temporal's history."""

import ast
import asyncio
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from temporalio import activity, workflow
from temporalio.api.failure.v1 import Failure
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from base.audit.api import AuditEventSerializer
from base.audit.models import AuditEvent
from base.backup_storage import services as backup_services
from base.backup_storage.connection import StorageError
from base.modules import apply, backup
from base.modules.bundle import Bundle, BundleError
from base.modules.models import Module
from base.runner import errors, prune_activities, prune_worker, roles
from base.runner import worker as main_worker
from base.runner.errors import DATA_CONVERTER, _db, _non_retryable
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
from fleet.operations.audit_api import OperationAuditSerializer
from fleet.operations.decisions import rejection_reasons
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
    task = SimpleNamespace(type="host.facts", args={})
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


# A failure raised in a workflow, not in an activity. Both take no argument, so that the history
# holds no secret as their input.
@workflow.defn(name="errmask_refuses", sandboxed=False)
class _Refuses:
    @workflow.run
    async def run(self) -> None:
        raise ApplicationError(LEAKY) from ValueError(LEAKY)


@workflow.defn(name="errmask_reraises", sandboxed=False)
class _Reraises:
    @workflow.run
    async def run(self) -> None:
        try:
            raise ValueError(LEAKY)
        except ValueError as exc:
            raise ApplicationError(HARMLESS) from exc


async def _history_of_workflow(flow: type) -> str:
    client = await main_worker._connect()
    queue = f"errmask-{uuid.uuid4().hex}"
    async with Worker(client, task_queue=queue, workflows=[flow]):
        run = await client.start_workflow(
            flow.run,  # type: ignore[attr-defined]
            id=queue,
            task_queue=queue,
            execution_timeout=timedelta(seconds=8),  # a failing workflow task is tried for ever
        )
        with pytest.raises(WorkflowFailureError):
            await run.result()
        return "".join(str(event) for event in (await run.fetch_history()).events)


@pytest.mark.integration
@pytest.mark.parametrize("flow", [_Refuses, _Reraises])
def test_temporal_keeps_no_secret_of_a_failed_workflow(flow):
    history = asyncio.run(_history_of_workflow(flow))
    assert "stack_trace" in history
    clean(history)


@pytest.mark.integration
@pytest.mark.parametrize("flow", [_Refuses, _Reraises])
def test_nothing_raw_is_kept_when_masking_raises(monkeypatch, flow):
    def broken(text: str) -> str:
        if PASSWORD in text:
            raise RuntimeError("masking broke")
        return text

    monkeypatch.setattr(errors, "scrub_error_text", broken)
    history = asyncio.run(_history_of_workflow(flow))
    assert "failure" in history
    for secret in SECRETS:
        assert secret not in history


def test_the_stack_trace_is_masked(tmp_path):
    source = tmp_path / "leaky.py"  # a stack trace quotes the line that raised
    source.write_text(f"raise ValueError('x')  # {DSN}\n")
    try:
        exec(compile(source.read_text(), str(source), "exec"), {})
    except ValueError as exc:
        failure = Failure()
        DATA_CONVERTER.failure_converter.to_failure(exc, DATA_CONVERTER.payload_converter, failure)
    assert "raise ValueError" in failure.stack_trace
    assert PASSWORD not in failure.stack_trace


def test_every_worker_connects_with_the_masking_converter():
    platform = Path(__file__).resolve().parents[1]
    connects: dict[str, list[str]] = {}
    workers = set()
    for path in platform.rglob("*.py"):
        name = path.relative_to(platform).as_posix()
        if "tests" in path.parts or name.startswith("."):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = ast.unparse(node.func)
            if called.split(".")[-1] == "Worker":
                workers.add(name)
            if called.endswith("Client.connect"):
                given = {k.arg: ast.unparse(k.value) for k in node.keywords}
                connects.setdefault(name, []).append(given.get("data_converter", ""))
    assert workers >= {"base/runner/worker.py", "base/runner/prune_worker.py"}
    # dispatch only starts, signals and describes runs: it serves no worker and sends no failure
    connects.pop("fleet/operations/dispatch.py")
    assert set(connects) >= workers
    assert {value for values in connects.values() for value in values} == {"DATA_CONVERTER"}


RAW = {"reason": LEAKY, "note": f"password={PASSWORD}"}  # a row from before reasons were masked


@pytest.mark.parametrize("serializer", [AuditEventSerializer, OperationAuditSerializer])
def test_an_old_reason_is_masked_when_the_audit_log_shows_it(serializer):
    shown = serializer().get_detail(AuditEvent(detail=RAW))
    clean(shown["reason"])
    assert shown["note"] == RAW["note"]  # only the reason
    assert serializer().get_detail(AuditEvent(detail={"reason": "stale_fence"})) == {
        "reason": "stale_fence"
    }


@pytest.mark.django_db
def test_the_reason_a_person_typed_for_a_rejection_stands_as_typed():
    typed = "Detail: the client wants it after 18:00"
    operation = make_operation()
    Operation.objects.filter(pk=operation.pk).update(state=Operation.State.REJECTED)
    operation.refresh_from_db()
    AuditEvent.objects.create(
        action="operation.rejected",
        target_type="operations.operation",
        target_id=str(operation.pk),
        detail={"reason": typed},
    )
    assert rejection_reasons([operation]) == {str(operation.pk): typed}


@pytest.mark.django_db
@pytest.mark.parametrize("reason", [LEAKY, "a" * (1000 - 25) + " " + DSN], ids=["whole", "cut"])
def test_why_a_module_installation_failed(reason):
    row = Module.objects.create(name="widgetry", state=Module.State.TO_INSTALL)
    apply.fail(apply.Wanted(install=["widgetry"]), reason, Path("a.dump"))
    row.refresh_from_db()
    for text in (row.failure, detail_of("module.apply_failed")):
        assert "fakepw" not in text and len(text) <= 1000
        if reason == LEAKY:
            clean(text)


@pytest.mark.parametrize("after", [0, 500 - 20], ids=["whole", "cut"])
def test_the_output_of_a_failed_bundle_build(tmp_path, after):
    # the end of the output is kept, so the cut leaves the end of the password
    text = f"{DSN} {'a' * after}" if after else LEAKY
    (tmp_path / "build.py").write_text(f"import sys\nsys.exit({text!r})\n")
    command = f'"{sys.executable}" "{tmp_path / "build.py"}"'
    bundle = Bundle(tmp_path / "dist", command, tmp_path, tmp_path / "assets.json")
    with pytest.raises(BundleError) as failed:
        bundle.build()
    assert "z" * 5 not in str(failed.value)
    if not after:
        clean(str(failed.value))


def test_the_person_who_installs_reads_no_secret(monkeypatch):
    def broke(*args: Any) -> None:
        raise apply.ApplyFailed(LEAKY)

    nothing = lambda *args: None  # noqa: E731
    monkeypatch.setattr(backup, "apply_lock", nullcontext)
    monkeypatch.setattr(backup, "take_backup", lambda: Path("a.dump"))
    monkeypatch.setattr(backup, "restore_backup", nothing)
    monkeypatch.setattr(backup, "finish_run", nothing)
    monkeypatch.setattr(apply, "wanted_now", lambda: apply.Wanted(disable=["widgetry"]))
    for step in ("check_dependencies", "check_files", "fail"):
        monkeypatch.setattr(apply, step, nothing)
    monkeypatch.setattr(apply, "Bundle", lambda *args: SimpleNamespace(rollback=nothing))
    monkeypatch.setattr(apply, "do_changes", broke)
    with pytest.raises(apply.ApplyFailed) as failed:
        apply.apply_modules(nothing)
    clean(str(failed.value))
    assert "The database is restored from a.dump" in str(failed.value)


def test_a_backup_that_fails_says_why_without_a_secret(monkeypatch, settings, tmp_path):
    settings.SHISO_BACKUP_DIR, settings.SHISO_BACKUP_MIN_FREE_MB = str(tmp_path), 0
    monkeypatch.setattr(backup, "_libpq_env", dict)
    failed_dump = SimpleNamespace(returncode=1, stderr=LEAKY)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: failed_dump)
    with pytest.raises(backup.ApplyRefused) as refused:
        backup.take_backup()
    clean(str(refused.value))
    assert "pg_dump failed, nothing was changed" in str(refused.value)


def test_a_restore_that_fails_still_says_what_to_do(monkeypatch):
    def refuse(**kwargs: Any) -> None:
        raise psycopg.OperationalError(LEAKY)

    monkeypatch.setattr(backup, "connections", SimpleNamespace(close_all=lambda: None))
    monkeypatch.setattr(backup, "_connect", refuse)
    with pytest.raises(backup.RestoreFailed) as failed:
        backup.restore_backup(Path("a.dump"))
    clean(str(failed.value))
    assert "Keep SHISO down" in str(failed.value) and "pg_restore" in str(failed.value)
