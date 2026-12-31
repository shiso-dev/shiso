"""P3, R5 and decisions 0171 point 6 and 0182 point 3 (audit MW-06): the password of the role
`shiso_prune` is used by a separate prune worker and never by the main worker, and the schema
owner's by neither; every prune of append-only data runs there, on its
own task queue; a prune that fails is recorded, never silent.

Interface these tests fix:
- `workflows/prune_worker.py`: `TASK_QUEUE`, `async serve()`, module-level names `Client` and
  `Worker` (as in `workflows/worker.py`); command `run_prune_worker`.
- `worker.build_schedule(job)` sends a job with `as_owner` to `prune_worker.TASK_QUEUE`.
- A failed `run_prune` writes the audit event its job names, `retention.prune_failed` for a prune
  (outcome failed, `detail["command"]`).
"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from base import scheduling
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.runner import prune_activities, prune_worker, worker
from base.runner.prune import PruneWorkflow
from base.tests.environment import PLATFORM_DIR
from fleet.operations.dispatch import TASK_QUEUE as MAIN_QUEUE
from workflows.tests.worker_fakes import (
    FakeClient,
    activity_named,
    activity_names,
    enabled_jobs,
    run_serve,
)

SECRET = "prune-password-sentinel-9f3a"
PRUNES = scheduling.prune_jobs()
OWNER = [job for job in PRUNES if job.role != "runtime"]
APPEND_ONLY = [job for job in OWNER if job.role == "prune"]
FAILED = "retention.prune_failed"


@pytest.fixture(autouse=True)
def switches(settings):
    settings.SHISO_DISCOVERY_SCHEDULE = True
    settings.SHISO_PRUNE_SCHEDULES = True
    settings.SHISO_COMMAND_SCHEDULES = True


@pytest.fixture
def owner_password(monkeypatch):
    monkeypatch.setenv("SHISO_PRUNE_DB_PASSWORD", SECRET)
    monkeypatch.setenv("SHISO_RECOVERY_KEY", SECRET)


@pytest.fixture
def no_owner_password(monkeypatch):
    monkeypatch.delenv("SHISO_PRUNE_DB_PASSWORD", raising=False)
    monkeypatch.delenv("SHISO_RECOVERY_KEY", raising=False)


class Spawned:
    """Stands in for subprocess.run: records each child's environment."""

    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.calls: list[Any] = []
        self.returncode, self.stderr = returncode, stderr

    def __call__(self, argv: Any, env: Any = None, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(env or {})
        return SimpleNamespace(returncode=self.returncode, stdout="done\n", stderr=self.stderr)


def test_the_owner_prunes_are_the_ones_the_modules_declare():
    assert OWNER and {job.command for job in OWNER} <= {job.command for job in PRUNES}


# 1. the main worker holds no owner credentials ---------------------------------------------


def test_no_module_the_main_worker_loads_names_the_owner_password():
    code = (
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "import django\n"
        "django.setup()\n"
        "import base.runner.worker, base.runner.management.commands.run_worker\n"
        "root = Path(os.getcwd())\n"
        "hits = []\n"
        "for name, mod in list(sys.modules.items()):\n"
        "    f = getattr(mod, '__file__', None)\n"
        "    if not f or not Path(f).is_relative_to(root) or 'tests' in Path(f).parts:\n"
        "        continue\n"
        "    if 'SHISO_MIGRATE_DB_PASSWORD' in Path(f).read_text(encoding='utf-8'):\n"
        "        hits.append(name)\n"
        "print(json.dumps(hits))\n"
    )
    env = {**__import__("os").environ, "DJANGO_SETTINGS_MODULE": "shiso.settings"}
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=PLATFORM_DIR, env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr[-800:]
    assert json.loads(done.stdout.strip().splitlines()[-1]) == []


@pytest.mark.django_db(transaction=True)
def test_the_main_worker_starts_and_serves_without_the_password(monkeypatch, no_owner_password):
    assert OWNER and all(job in enabled_jobs() for job in OWNER)  # owner jobs are on
    workers = run_serve(worker, monkeypatch, FakeClient())
    assert [w.kwargs["task_queue"] for w in workers] == [MAIN_QUEUE]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("job", OWNER, ids=lambda j: j.command)
def test_the_main_worker_never_runs_an_owner_prune_or_hands_on_the_password(
    monkeypatch, owner_password, job
):
    main = run_serve(worker, monkeypatch, FakeClient())[0]
    spawned = Spawned()
    monkeypatch.setattr(subprocess, "run", spawned)
    run_prune = activity_named(main, "run_prune")
    if run_prune is not None:  # kept for the prunes that do not need the owner
        with pytest.raises(Exception):  # noqa: B017
            run_prune(job.command, True)
    assert all(SECRET not in env.values() for env in spawned.calls)
    assert all(env.get("SHISO_DB_USER") != "shiso_migrate" for env in spawned.calls)


@pytest.mark.django_db(transaction=True)
def test_a_prune_that_needs_no_owner_runs_in_the_main_worker_without_the_password(
    monkeypatch, owner_password
):
    plain = [job for job in PRUNES if job.role == "runtime"]
    main = run_serve(worker, monkeypatch, FakeClient())[0]
    run_prune = activity_named(main, "run_prune")
    assert run_prune is not None, "the main worker must run the plain prunes"
    spawned = Spawned()
    monkeypatch.setattr(subprocess, "run", spawned)
    for job in plain:
        run_prune(job.command, False)
    assert len(spawned.calls) == len(plain)
    assert all(SECRET not in env.values() for env in spawned.calls)


# 2. the prune worker ----------------------------------------------------------------------


def test_the_prune_worker_has_a_queue_of_its_own():
    assert prune_worker.TASK_QUEUE and prune_worker.TASK_QUEUE != MAIN_QUEUE


@pytest.mark.parametrize("job", scheduling.declared(), ids=lambda j: j.id)
def test_every_declared_job_is_started_on_the_queue_of_the_worker_that_may_run_it(job):
    queue = worker.build_schedule(job).action.task_queue  # type: ignore[attr-defined]
    assert queue == (prune_worker.TASK_QUEUE if job.role != "runtime" else MAIN_QUEUE)


@pytest.mark.django_db(transaction=True)
def test_the_prune_worker_polls_its_queue_and_runs_only_prunes(monkeypatch, owner_password):
    client = FakeClient()
    (prune,) = run_serve(prune_worker, monkeypatch, client)
    assert prune.kwargs["task_queue"] == prune_worker.TASK_QUEUE
    assert prune.kwargs["workflows"] == [PruneWorkflow]
    assert activity_names(prune) == {"run_prune"}
    assert client.created == []  # the main worker owns the schedules (one way)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("job", APPEND_ONLY, ids=lambda j: j.command)
def test_the_prune_worker_gives_an_append_only_prune_the_prune_password(
    monkeypatch, owner_password, job
):
    (prune,) = run_serve(prune_worker, monkeypatch, FakeClient())
    spawned = Spawned()
    monkeypatch.setattr(subprocess, "run", spawned)
    run_prune = activity_named(prune, "run_prune")
    assert run_prune is not None
    run_prune(job.command, True)
    (env,) = spawned.calls
    assert env["SHISO_PRUNE_DB_PASSWORD"] == SECRET
    assert env.get("SHISO_DB_USER") != "shiso_migrate"
    assert not [k for k in env if k.startswith("SHISO_MIGRATE_")]


def test_the_prune_worker_refuses_to_start_without_the_password_and_names_the_jobs(
    monkeypatch, no_owner_password
):
    with pytest.raises(BaseException) as refused:  # noqa: B017  (SystemExit or an error)
        run_serve(prune_worker, monkeypatch, FakeClient())
    assert all(job.id in str(refused.value) for job in APPEND_ONLY)


@pytest.mark.django_db(transaction=True)
def test_the_prune_worker_needs_no_password_when_no_owner_job_is_enabled(
    monkeypatch, no_owner_password, settings
):
    settings.SHISO_PRUNE_SCHEDULES = False
    settings.SHISO_COMMAND_SCHEDULES = False  # the sample partitions need the password too
    assert not any(job in enabled_jobs() for job in OWNER)
    assert len(run_serve(prune_worker, monkeypatch, FakeClient())) == 1


# 4. a failed prune is reported, never silent ----------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("job", OWNER, ids=lambda j: j.command)
def test_a_prune_that_lacks_the_password_is_recorded_as_failed(monkeypatch, no_owner_password, job):
    monkeypatch.setattr(subprocess, "run", Spawned())
    with pytest.raises(Exception):  # noqa: B017
        prune_activities.run_prune(job.command, True)
    event = AuditEvent.objects.get(action=job.failed_action, detail__command=job.command)
    assert event.outcome == AuditEvent.Outcome.FAILED
    assert event.actor_id == system_actor().pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("job", PRUNES, ids=lambda j: j.command)
def test_a_prune_command_that_exits_with_an_error_is_recorded_as_failed(
    monkeypatch, owner_password, job
):
    monkeypatch.setattr(subprocess, "run", Spawned(returncode=1, stderr="boom"))
    with pytest.raises(Exception):  # noqa: B017
        prune_activities.run_prune(job.command, job.role != "runtime")
    failed = AuditEvent.objects.filter(action=job.failed_action, detail__command=job.command)
    assert failed.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("job", PRUNES, ids=lambda j: j.command)
def test_a_prune_that_succeeds_records_no_failure(monkeypatch, owner_password, job):
    monkeypatch.setattr(subprocess, "run", Spawned())
    assert prune_activities.run_prune(job.command, job.role != "runtime") == "done"
    assert not AuditEvent.objects.filter(action__in=(FAILED, job.failed_action)).exists()


def test_the_failure_event_has_an_audit_event_type_row():
    """Every audit action is declared in a module's `audit_auditeventtype_data.xml`."""
    files = [p for p in Path(PLATFORM_DIR).glob("*/**/data/audit_auditeventtype_data.xml")]
    assert any(f'<field name="action">{FAILED}</field>' in p.read_text("utf-8") for p in files)
