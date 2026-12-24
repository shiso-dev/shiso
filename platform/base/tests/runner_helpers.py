"""What the two files about the runner of scheduled work share. `base.runner` is imported inside
the functions, so a missing part fails the test that needs it and not the whole file."""

import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from temporalio.converter import default as default_converter

from base.accounts.models import User
from base.audit.services import forget_detail_keys

from .environment import PLATFORM_DIR
from .invitations_grants_helpers import api_as
from .outbox_helpers import dispatcher_env

OWNER, PRUNE, BACKUP = "owner-sentinel-1a", "prune-sentinel-2b", "recovery-sentinel-3c"
SECRETS = {
    "SHISO_MIGRATE_DB_PASSWORD": OWNER,
    "SHISO_PRUNE_DB_PASSWORD": PRUNE,
    "SHISO_RECOVERY_KEY": BACKUP,
}


def runner(name: str) -> Any:
    return import_module(f"base.runner.{name}")


class Spawned:
    """Stands in for `subprocess.run`: keeps each child's command line and environment."""

    def __init__(self, returncode: int = 0, stdout: str = "done\n", stderr: str = "") -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.answer = {"returncode": returncode, "stdout": stdout, "stderr": stderr}

    def __call__(self, argv: list[str], env: dict[str, str], **kwargs: Any) -> SimpleNamespace:
        self.calls.append((argv, env))
        return SimpleNamespace(**self.answer)


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> Spawned:
    found = Spawned()
    monkeypatch.setattr(subprocess, "run", found)
    return found


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A container that holds every secret, each as a variable and as a file."""
    for name, value in SECRETS.items():
        (tmp_path / name).write_text(value + "\n", encoding="utf-8")
        monkeypatch.setenv(name, value)
        monkeypatch.setenv(f"{name}_FILE", str(tmp_path / name))


@pytest.fixture
def add_module(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, settings: Any
) -> Iterator[Callable[..., Any]]:
    """Load one more module, made of the given files; an add-on unless `core`."""
    root = tmp_path / "modules"
    root.mkdir()
    monkeypatch.syspath_prepend(str(root))

    def add(name: str, *, core: bool = False, **files: str) -> Any:
        folder = root / name
        folder.mkdir()
        (folder / "__init__.py").write_text("", encoding="utf-8")
        for file, text in files.items():
            (folder / f"{file}.py").write_text(text, encoding="utf-8")
        module = SimpleNamespace(
            name=name,
            path=settings.BASE_DIR / name if core else folder,
            manifest={"depends": []},
            apps=[],
        )
        settings.SHISO_MODULES = [*settings.SHISO_MODULES, module]
        return module

    modules, before = settings.SHISO_MODULES, set(sys.modules)
    yield add
    for name in set(sys.modules) - before:
        if str(root) in str(getattr(sys.modules[name], "__file__", "")):
            del sys.modules[name]
    settings.SHISO_MODULES = modules
    forget_detail_keys()  # the module's own event goes with the test's rows, without a signal


def job(command: str, role: str = "runtime", more: str = "", kind: str = "prune") -> str:
    """The text of a `schedules.py` with one job; `more` is what else it gives `kind`."""
    return (
        "from datetime import timedelta\n"
        f"from base.scheduling import {kind}\n"
        f"SCHEDULES = [{kind}({command!r}, timedelta(days=1), role={role!r}, {more})]\n"
    )


def add_on_folder(root: Path, name: str, **files: str) -> Path:
    """An add-on on the disk, for a process of its own (`SHISO_ADDONS_PATH`)."""
    folder = root / name
    folder.mkdir()
    manifest = {
        "name": name, "version": f"{settings.SHISO_SERIES}.1.0.0",
        "summary": "x", "author": "x",
        "license": "LGPL-3.0-only", "depends": ["base"], "contract": 1,
    }  # fmt: skip
    app = f"from django.apps import AppConfig\nclass C(AppConfig):\n    name = {name!r}\n"
    for file, text in {
        "__init__": "",
        "apps": app,
        "__manifest__": repr(manifest),
        **files,
    }.items():
        (folder / f"{file}.py").write_text(text, encoding="utf-8")
    return folder


@pytest.fixture
def last_run() -> Iterator[Callable[[timedelta | None], None]]:
    """Set how long ago any job last ran well; None forgets it. The cache outlives a test."""

    def ago(age: timedelta | None) -> None:
        cache.delete(runner("runs").ANY_JOB)
        if age is not None:
            cache.set(runner("runs").ANY_JOB, timezone.now() - age, timeout=None)

    yield ago
    ago(None)


def attention(user: User, **params: str) -> list[dict[str, Any]]:
    """The rows about scheduled work that `user` gets on Attention, and that `count` agrees."""
    answer = api_as(user).get("/api/v1/attention", {"page_size": "100", **params})
    assert answer.status_code == 200, answer.content
    page = answer.json()
    assert page["count"] == len(page["results"])
    return [row for row in page["results"] if row["kind"] == "scheduled_work"]


def loaded_by(code: str, **env: str) -> set[str]:
    """The modules a fresh process holds after `code`, which runs once Django is ready."""
    code = (
        "import django; django.setup()\n"
        f"{code}\n"
        "import json, sys; print('LOADED ' + json.dumps(sorted(sys.modules)))\n"
        "sys.stdout.flush(); import os; os._exit(0)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=PLATFORM_DIR, env=dispatcher_env(**env),
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    lines = [x for x in done.stdout.splitlines() if x.startswith("LOADED ")]
    assert lines, done.stderr[-1500:]
    return set(json.loads(lines[0].removeprefix("LOADED ")))


def of_the_workers(loaded: set[str]) -> set[str]:
    """What only a worker may load: Temporal, the runner's own files and the modules' work."""
    web_may = {f"base.runner{x}" for x in ("", ".apps", ".queues", ".names", ".runs")}
    ours = {m.name for m in settings.SHISO_MODULES}
    return {
        name
        for name in loaded - web_may
        if name.split(".")[0] == "temporalio"
        or name.startswith("base.runner.")
        or (name.split(".")[0] in ours and name.split(".")[1:] in (["jobs"], ["job_workflows"]))
    }


def web_process(user: User) -> str:
    """The code of a web process that answers Attention, a list and the Modules page."""
    return (
        "from django.conf import settings; settings.ALLOWED_HOSTS = ['testserver']\n"
        "import shiso.wsgi\n"
        "from base.accounts.models import User\n"
        "from base.tests.invitations_grants_helpers import api_as\n"
        f"api = api_as(User.objects.get(pk={user.pk}))\n"
        "for path in ('attention', 'models/tenancy.client/', 'models/modules.module/'):\n"
        "    answer = api.get('/api/v1/' + path)\n"
        "    assert answer.status_code == 200, (path, answer.content)\n"
    )


def as_temporal_keeps_it(error: BaseException) -> str:
    """The failure as Temporal writes it into a run's history: causes and stack traces too."""
    from temporalio.api.failure.v1 import Failure

    failure = Failure()
    converter = default_converter()
    converter.failure_converter.to_failure(error, converter.payload_converter, failure)
    return str(failure)


def saved_form(job: Any) -> dict[str, Any]:
    """A job as `tests/data/schedules.json` keeps it: without the name of our queue."""
    TASK_QUEUE = runner("queues").TASK_QUEUE
    schedule = runner("worker").build_schedule(job)
    action = schedule.action
    return {
        "id": action.id.replace(TASK_QUEUE, "<queue>", 1),
        "workflow": action.workflow,
        "args": list(action.args),
        "queue": action.task_queue.replace(TASK_QUEUE, "<queue>", 1),
        "every": schedule.spec.intervals[0].every.total_seconds(),
        "catchup": schedule.policy.catchup_window.total_seconds(),
        "overlap": schedule.policy.overlap.name,
        "timeout": action.execution_timeout.total_seconds(),
        "enabled_by": job.enabled_by,
        "module": job.owner_module,
    }
