"""The one runner of scheduled work, with every module loaded: which worker may run a job, which
secret the job's process is given, and what each module adds. A SHISO with only `base` is asked the
same in `base/tests/test_runner_base_alone.py`."""

import asyncio
import json
import logging
import subprocess
import sys
from collections import Counter
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings as project
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base import scheduling
from base.accounts.models import ExternalId
from base.audit.models import AuditEvent, AuditEventType
from base.tests.environment import PLATFORM_DIR
from base.tests.invitations_grants_helpers import make_admin
from base.tests.runner_helpers import (
    BACKUP,
    PRUNE,
    SECRETS,
    as_temporal_keeps_it,
    job,
    loaded_by,
    of_the_workers,
    runner,
    saved_form,
    web_process,
)
from base.tests.runner_helpers import add_module as add_module
from base.tests.runner_helpers import secrets as secrets
from base.tests.runner_helpers import spawned as spawned
from base.view_engine.data_files import load_data
from workflows.tests.worker_fakes import FakeClient, activity_named, activity_names, run_serve

FAILED = "retention.prune_failed"
SAVED = json.loads((Path(__file__).parent / "data" / "schedules.json").read_text("utf-8"))
committed = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def switches(settings):
    settings.SHISO_DISCOVERY_SCHEDULE = True
    settings.SHISO_PRUNE_SCHEDULES = True


@pytest.fixture
def a_job_of_each_role(add_module):
    add_module("backups", core=True, schedules=job("backup_run", "backup"))
    add_module("tidy", schedules=job("tidy_up", "prune"))
    return {"runtime": "prune_sessions", "prune": "tidy_up", "backup": "backup_run"}


# the main worker holds no secret ----------------------------------------------------------------


def test_the_main_worker_starts_without_a_special_password_and_never_loads_the_roles(monkeypatch):
    for name in SECRETS:
        monkeypatch.delenv(name, raising=False)
    loaded = loaded_by(
        "import base.runner.management.commands.run_worker\n"
        "from base.runner import worker\n"
        "from workflows.tests.worker_fakes import FakeClient, run_serve\n"
        "import pytest\n"
        "assert len(run_serve(worker, pytest.MonkeyPatch(), FakeClient())) == 1\n",
        SHISO_PRUNE_SCHEDULES="1",
    )
    assert "base.runner.worker" in loaded
    assert not {"base.runner.roles", "base.runner.prune_worker"} & loaded


def test_the_prune_worker_loads_no_modules_own_work():
    """It holds the secrets, so no `jobs.py`, an add-on's least of all, runs inside it."""
    loaded = loaded_by("import base.runner.prune_worker\n")
    assert not {n for n in loaded if n.endswith((".jobs", ".job_workflows"))}
    assert not {"base.runner.worker", "workflows.activities"} & loaded


@committed
@pytest.mark.parametrize("says", [True, False], ids=["special", "plain"])
@pytest.mark.parametrize("role", ["prune", "backup"])
def test_the_main_worker_refuses_a_job_of_another_role_whatever_the_argument_says(
    a_job_of_each_role, secrets, spawned, role, says
):
    command = a_job_of_each_role[role]
    with pytest.raises(Exception, match=command) as refused:
        runner("prune_activities").run_plain_prune(command, says)
    assert refused.value.non_retryable  # type: ignore[attr-defined]
    assert spawned.calls == []
    assert AuditEvent.objects.filter(action=FAILED, detail__command=command).count() == 1


# what a job's process is given ------------------------------------------------------------------


def held(env: dict[str, str]) -> set[str]:
    return {name.removesuffix("_FILE") for name in env} & set(SECRETS)


@committed
@pytest.mark.parametrize("says", [True, False], ids=["special", "plain"])
@pytest.mark.parametrize(
    ("role", "given"),
    [
        ("runtime", set()),
        ("prune", {"SHISO_PRUNE_DB_PASSWORD"}),
        ("backup", {"SHISO_RECOVERY_KEY"}),
    ],
)
def test_a_job_in_the_prune_worker_is_given_only_the_secret_of_its_own_role(
    a_job_of_each_role, secrets, spawned, role, given, says
):
    runner("prune_activities").run_prune(a_job_of_each_role[role], says)
    ((argv, env),) = spawned.calls
    assert held(env) == given
    assert {f"{name}_FILE" in env for name in given} <= {True}  # both forms, or none
    values = set(SECRETS.values()) - {SECRETS[name] for name in given}
    assert not values & set(env.values())
    assert not [part for part in argv for value in SECRETS.values() if value in part]


@committed
def test_a_plain_job_in_the_main_worker_is_given_no_secret(secrets, spawned):
    runner("prune_activities").run_plain_prune("prune_sessions", False)
    ((_, env),) = spawned.calls
    assert held(env) == set() and not set(SECRETS.values()) & set(env.values())


@pytest.mark.parametrize("role", ["prune", "backup"])
def test_the_prune_worker_does_not_start_without_the_secret_of_a_role_and_names_the_jobs(
    monkeypatch, secrets, add_module, role
):
    add_module("backups", core=True, schedules=job("backup_run", "backup"))
    name = {"prune": "SHISO_PRUNE_DB_PASSWORD", "backup": "SHISO_RECOVERY_KEY"}[role]
    monkeypatch.delenv(name)
    monkeypatch.delenv(f"{name}_FILE")
    with pytest.raises(RuntimeError, match=name) as refused:
        run_serve(runner("prune_worker"), monkeypatch, FakeClient())
    for one in scheduling.declared():
        assert (one.id in str(refused.value)) == (one.role == role)


def test_the_prune_worker_starts_with_secrets_that_come_from_files(
    monkeypatch, secrets, add_module
):
    add_module("backups", core=True, schedules=job("backup_run", "backup"))
    for name in SECRETS:
        monkeypatch.delenv(name)
    assert len(run_serve(runner("prune_worker"), monkeypatch, FakeClient())) == 1


# the web and the live process -------------------------------------------------------------------


@committed
def test_the_web_process_loads_no_temporal_and_no_modules_work():
    assert of_the_workers(loaded_by(web_process(make_admin()))) == set()


def test_the_live_process_loads_no_temporal_and_no_modules_work():
    loaded = loaded_by("import shiso.asgi", SHISO_URLCONF="shiso.live_urls")
    assert "shiso.live_urls" in loaded and of_the_workers(loaded) == set()


# no secret in a text ----------------------------------------------------------------------------

PRINTS = """
import os, sys
name = {name!r}
text = os.environ.get(name) or open(os.environ[name + "_FILE"]).read().strip()
print("{before}" + text + "{after}", file=sys.{stream})
sys.exit({code})
"""


@pytest.fixture
def prints(monkeypatch, tmp_path):
    """The command is a real process that prints its own secret."""

    def make(**fields: Any) -> None:
        fields = {"before": "the key is ", "after": " and so on"} | fields
        file = tmp_path / "manage.py"
        file.write_text(PRINTS.format(**fields), encoding="utf-8")
        monkeypatch.setattr(runner("prune_activities"), "MANAGE", file)

    return make


ROLE_SECRETS = [
    ("prune", "SHISO_PRUNE_DB_PASSWORD", PRUNE),
    ("backup", "SHISO_RECOVERY_KEY", BACKUP),
]


@committed
@pytest.mark.parametrize("form", ["variable", "file"])
@pytest.mark.parametrize(("role", "name", "value"), ROLE_SECRETS)
def test_a_command_that_prints_its_secret_and_fails_leaves_it_nowhere(
    a_job_of_each_role, secrets, prints, monkeypatch, caplog, role, name, value, form
):
    monkeypatch.delenv(name if form == "file" else f"{name}_FILE")
    prints(name=name, stream="stderr", code=1)
    command = a_job_of_each_role[role]
    with caplog.at_level(logging.DEBUG), pytest.raises(Exception, match="and so on") as failed:
        runner("prune_activities").run_prune(command, True)
    event = AuditEvent.objects.get(action=FAILED, detail__command=command)
    assert "and so on" in event.detail["reason"]
    for text in (str(event.detail), as_temporal_keeps_it(failed.value), caplog.text):
        assert value not in text


@committed
@pytest.mark.parametrize(("role", "name", "value"), ROLE_SECRETS)
def test_a_command_that_prints_its_secret_and_ends_well_returns_it_nowhere(
    a_job_of_each_role, secrets, prints, role, name, value
):
    """The last line is the result of the run, which Temporal keeps."""
    prints(name=name, stream="stdout", code=0)
    line = runner("prune_activities").run_prune(a_job_of_each_role[role], True)
    assert value not in line and "and so on" in line


@committed
def test_a_secret_on_the_edge_of_the_kept_text_leaves_no_half(a_job_of_each_role, secrets, prints):
    keep = runner("prune_activities").MAX_REASON
    prints(
        name="SHISO_RECOVERY_KEY", stream="stderr", code=1,
        before="x" * keep, after="y" * (keep - len(BACKUP) // 2),
    )  # fmt: skip
    with pytest.raises(Exception, match="yyy") as failed:
        runner("prune_activities").run_prune(a_job_of_each_role["backup"], True)
    assert BACKUP[len(BACKUP) // 2 + 1 :] not in str(failed.value)


@committed
def test_a_key_of_several_lines_is_removed_line_by_line(
    a_job_of_each_role, secrets, monkeypatch, spawned
):
    monkeypatch.setenv("SHISO_RECOVERY_KEY", "first-line-of-key\nsecond-line-of-key")
    spawned.answer |= {"returncode": 1, "stderr": "bad key: second-line-of-key"}
    with pytest.raises(Exception, match="bad key") as failed:
        runner("prune_activities").run_prune(a_job_of_each_role["backup"], True)
    assert "second-line-of-key" not in str(failed.value)


# only declared jobs -----------------------------------------------------------------------------


@committed
@pytest.mark.parametrize("name", ["migrate", "prune", "", "x" * 300, "a\x00b"])
@pytest.mark.parametrize("activity", ["run_plain_prune", "run_prune"])
def test_a_command_no_module_declares_is_refused_and_recorded(secrets, spawned, activity, name):
    with pytest.raises(Exception, match="declare") as refused:
        getattr(runner("prune_activities"), activity)(name, False)
    assert refused.value.non_retryable  # type: ignore[attr-defined]
    assert spawned.calls == []
    assert (
        AuditEvent.objects.get(action="schedule.command_failed").outcome
        == AuditEvent.Outcome.FAILED
    )


# wrong declarations stop the start --------------------------------------------------------------

WRONG = [
    ("owner", True, "role"),  # a role that does not exist
    ("backup", False, "backup"),  # the recovery key is for SHISO's own modules
]


@pytest.mark.parametrize(("role", "core", "says"), WRONG)
def test_a_wrong_role_stops_both_workers_and_names_the_module(
    add_module, secrets, monkeypatch, role, core, says
):
    add_module("wrongrole", core=core, schedules=job("wrong_job", role))
    for name in ("worker", "prune_worker"):
        with pytest.raises(ImproperlyConfigured, match="wrongrole") as refused:
            run_serve(runner(name), monkeypatch, FakeClient())
        assert says in str(refused.value)


def test_a_wrong_role_stops_every_process_of_shiso(tmp_path):
    folder = tmp_path / "wrongrole"
    folder.mkdir()
    manifest = {
        "name": "wrongrole", "version": f"{project.SHISO_SERIES}.1.0.0",
        "summary": "x", "author": "x",
        "license": "LGPL-3.0-only", "depends": ["base"], "contract": 1,
    }  # fmt: skip
    files = {
        "__init__": "",
        "apps": "from django.apps import AppConfig\nclass C(AppConfig):\n    name = 'wrongrole'\n",
        "__manifest__": repr(manifest),
        "schedules": job("wrong_job", "backup"),
    }
    for name, text in files.items():
        (folder / f"{name}.py").write_text(text, encoding="utf-8")
    from base.tests.outbox_helpers import dispatcher_env

    done = subprocess.run(
        [sys.executable, "-c", "import django; django.setup()"], cwd=PLATFORM_DIR,
        env=dispatcher_env(SHISO_ADDONS_PATH=str(tmp_path), SHISO_LOAD_ADDONS="all"),
        capture_output=True, text=True,
    )  # fmt: skip
    assert done.returncode != 0
    assert "wrongrole" in done.stderr and "backup" in done.stderr


def test_an_add_on_may_use_the_role_prune(add_module):
    add_module("tidy", schedules=job("tidy_up", "prune"))
    assert scheduling.declared()[-1].role == "prune"


def test_two_modules_cannot_declare_the_same_command(add_module):
    """Which of two declarations decides about the role would depend on the order of loading."""
    add_module("copycat", schedules=job("prune_audit_events"))
    with pytest.raises(ImproperlyConfigured, match="copycat") as refused:
        scheduling.declared()
    assert "base" in str(refused.value) and "prune_audit_events" in str(refused.value)


# what a module brings ---------------------------------------------------------------------------

WORKFLOW = (
    "from temporalio import workflow\n"
    "@workflow.defn\n"
    "class {name}:\n"
    "    @workflow.run\n"
    "    async def run(self) -> int:\n"
    "        return 1\n"
)
JOBS = (
    "from temporalio import activity\n"
    "from {module}.job_workflows import {name}\n"
    "@activity.defn(name={activity!r})\n"
    "def fetch() -> int:\n"
    "    return 1\n"
    "WORKFLOWS = [{name}]\n"
    "ACTIVITIES = [fetch]\n"
)


def own_work(module: str, name: str, activity: str) -> dict[str, str]:
    return {
        "job_workflows": WORKFLOW.format(name=name),
        "jobs": JOBS.format(module=module, name=name, activity=activity),
    }


def collected() -> tuple[list[Any], list[Any]]:
    from django.conf import settings

    found: tuple[list[Any], list[Any]] = runner("worker").collect(settings.SHISO_MODULES)
    return found


def test_a_modules_own_workflow_and_activity_join_after_those_of_shiso(add_module):
    before = collected()
    add_module("fetcher", **own_work("fetcher", "FetchWorkflow", "fetch_repository"))
    workflows, activities = collected()
    assert [w.__name__ for w in workflows] == [*(w.__name__ for w in before[0]), "FetchWorkflow"]
    assert len(activities) == len(before[1]) + 1


def test_the_main_worker_serves_what_the_modules_list():
    worker = runner("worker")
    assert {w.__name__ for w in worker.WORKFLOWS} == {
        "PruneWorkflow", "OperationWorkflow", "HostDiscoveryWorkflow", "LeaseSweepWorkflow",
        "RescanWorkflow",
    }  # fmt: skip
    assert (worker.WORKFLOWS, worker.ACTIVITIES) == collected()


BROKEN = {
    "does not load": {"jobs": "import nothing_of_that_name\n"},
    "has no lists": {"jobs": "ACTIVITIES = []\n"},
    "lists something else": {"jobs": "WORKFLOWS = [int]\nACTIVITIES = []\n"},
    "lists a plain function": {"jobs": "WORKFLOWS = []\nACTIVITIES = [len]\n"},
}


@pytest.mark.parametrize("files", BROKEN.values(), ids=BROKEN.keys())
def test_a_broken_jobs_file_stops_the_main_worker_and_names_the_module(add_module, files):
    add_module("brokenjobs", **files)
    with pytest.raises(ImproperlyConfigured, match="brokenjobs"):
        collected()


@pytest.mark.parametrize(
    ("workflow", "activity", "owner"),
    [
        ("PruneWorkflow", "fetch_repository", "base"),
        ("FetchWorkflow", "run_prune", "base"),  # `run_plain_prune` is registered as `run_prune`
        ("FetchWorkflow", "start_rescans", "workflows"),
    ],
)
def test_a_name_two_modules_use_stops_the_main_worker_and_names_both(
    add_module, workflow, activity, owner
):
    add_module("secondone", **own_work("secondone", workflow, activity))
    with pytest.raises(ImproperlyConfigured, match="secondone") as refused:
        collected()
    assert owner in str(refused.value)


# the schedules ----------------------------------------------------------------------------------


def test_every_schedule_is_the_one_it_was_before_the_runner_moved():
    """`data/schedules.json` was written by the code before the move. A new job gets a line there;
    a changed line is a change for every installation."""
    now = [saved_form(one) for one in scheduling.declared()]
    assert Counter(map(json.dumps, now)) == Counter(map(json.dumps, SAVED))


def test_the_jobs_of_a_module_that_is_no_longer_loaded_go_and_those_of_others_stay(settings):
    worker = runner("worker")
    client = FakeClient({"another-queue:shiso-lease-sweep": None})  # type: ignore[dict-item]
    asyncio.run(worker.reconcile_schedules(client))
    everything = set(client.schedules)
    settings.SHISO_MODULES = [m for m in settings.SHISO_MODULES if m.name == "base"]
    base = {worker.schedule_id(one.id) for one in scheduling.declared()}
    asyncio.run(worker.reconcile_schedules(client))
    assert len(base) == 5 and base < everything
    assert set(client.schedules) == base | {"another-queue:shiso-lease-sweep"}


def test_the_prune_worker_still_serves_one_workflow_and_one_activity(monkeypatch, secrets):
    (built,) = run_serve(runner("prune_worker"), monkeypatch, FakeClient())
    assert [w.__name__ for w in built.kwargs["workflows"]] == ["PruneWorkflow"]
    assert activity_names(built) == {"run_prune"}
    assert activity_named(built, "run_prune") is runner("prune_activities").run_prune


# the audit type moves to base -------------------------------------------------------------------

NAME = "audit_auditeventtype_retention_prune_failed"
BEFORE = [("accounts", "0034_move_permission_records_to_fleet")]


@committed
def test_the_moved_audit_type_keeps_its_one_row_forward_and_back():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()

    def owners() -> list[str]:
        return list(ExternalId.objects.filter(name=NAME).values_list("module", flat=True))

    try:
        load_data()
        kept = AuditEventType.objects.get(action=FAILED).pk
        assert owners() == ["base"]
        MigrationExecutor(connection).migrate(BEFORE)
        assert owners() == ["workflows"]
        MigrationExecutor(connection).migrate(leaves)
        load_data()
        assert owners() == ["base"]
        assert AuditEventType.objects.get(action=FAILED).pk == kept
    finally:
        MigrationExecutor(connection).migrate(leaves)


# the dev container's start ----------------------------------------------------------------------


@pytest.mark.parametrize(("loads", "starts"), [("none", False), ("installed", True)])
def test_the_dispatcher_starts_only_where_its_module_is_loaded(loads, starts):
    script = (PLATFORM_DIR.parent / "deploy" / "dev" / "run-platform.sh").read_text("utf-8")
    after = script.split("\n}\n", 1)[1]  # what follows `keep()`
    lines = [x for x in after.splitlines() if "run_dispatcher" in x or x.strip() == "fi"]
    from base.tests.outbox_helpers import dispatcher_env

    done = subprocess.run(
        ["bash", "-c", 'keep() { echo "KEPT $*"; }\n' + "\n".join(lines) + "\nwait"],
        cwd=PLATFORM_DIR.parent, env=dispatcher_env(SHISO_LOAD_ADDONS=loads),
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert ("KEPT python platform/manage.py run_dispatcher" in done.stdout) == starts, done.stderr


def test_the_old_places_are_gone():
    for name in ("worker", "prune_worker", "prune", "prune_activities", "prune_owner"):
        with pytest.raises(ModuleNotFoundError):
            import_module(f"workflows.{name}")
