"""The one runner of scheduled work, with every module loaded: which worker may run a job, which
secret the job's process is given, and what each module adds. A SHISO with only `base` is asked the
same in `base/tests/test_runner_base_alone.py`."""

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from rest_framework.test import APIClient
from temporalio import workflow
from temporalio.testing import ActivityEnvironment

from base import scheduling
from base.accounts.level_sets import LEVELS
from base.accounts.models import ExternalId, PersonCapability
from base.accounts.services import create_service_account
from base.audit.models import AuditEvent, AuditEventType
from base.audit.services import forget_detail_keys
from base.tests.environment import PLATFORM_DIR
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tests.outbox_helpers import dispatcher_env, run_async, temporal
from base.tests.runner_helpers import (
    BACKUP,
    PRUNE,
    SECRETS,
    add_on_folder,
    as_temporal_keeps_it,
    attention,
    job,
    loaded_by,
    of_the_workers,
    runner,
    saved_form,
    web_process,
)
from base.tests.runner_helpers import add_module as add_module
from base.tests.runner_helpers import last_run as last_run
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


def test_the_worker_cuts_each_recovery_key_from_what_a_job_says(monkeypatch):
    new, old = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("SHISO_RECOVERY_KEY", f"{new}, {old}")
    monkeypatch.delenv("SHISO_RECOVERY_KEY_FILE", raising=False)
    assert runner("roles").secrets(scheduling.BACKUP) == [new, old]


@pytest.mark.parametrize("form", ["variable", "file"])
def test_inside_the_job_each_recovery_key_is_cut_from_log_lines_and_audit_texts(tmp_path, form):
    """The list holds a replaced key behind the new one; a text can show either alone."""
    new, old = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    (tmp_path / "key").write_text(f"{new},\n{old}\n", encoding="utf-8")
    given = {"variable": {"SHISO_RECOVERY_KEY": f"{new},{old}"},
             "file": {"SHISO_RECOVERY_KEY_FILE": str(tmp_path / "key")}}[form]  # fmt: skip
    loaded_by(
        "import logging\n"
        "from base.audit.redaction import ScrubFilter, scrub_document\n"
        f"for key in ({new!r}, {old!r}):\n"
        "    line = logging.LogRecord('x', 40, 'x', 1, 'saw %s', (key,), None)\n"
        "    assert ScrubFilter().filter(line).getMessage() == 'saw ***'\n"
        "    assert scrub_document(['bad ' + key]) == ['bad ***']\n"
        "assert scrub_document('a b') == 'a b'\n",
        **given,
    )


@committed
@pytest.mark.parametrize("form", ["variable", "file"])
def test_a_command_that_prints_its_secret_and_passes_its_limit_leaves_it_nowhere(
    add_module, secrets, prints, monkeypatch, caplog, form
):
    """Also rule 15: past its limit a job is stopped, and its event is written."""
    name = "SHISO_RECOVERY_KEY"
    monkeypatch.delenv(name if form == "file" else f"{name}_FILE")
    add_module(
        "backups", core=True, schedules=job("backup_run", "backup", "limit=timedelta(seconds=2)")
    )
    prints(name=name, stream="stderr", code="(sys.stderr.flush(), __import__('time').sleep(60))")
    began = time.monotonic()
    with caplog.at_level(logging.DEBUG), pytest.raises(Exception, match="limit") as failed:
        runner("prune_activities").run_prune("backup_run", True, 2)
    assert time.monotonic() - began < 30
    assert failed.value.non_retryable  # type: ignore[attr-defined]
    event = AuditEvent.objects.get(action=FAILED, detail__command="backup_run")
    for text in (str(event.detail), as_temporal_keeps_it(failed.value), caplog.text):
        assert BACKUP not in text


@committed
@pytest.mark.parametrize("waited", [0, 3600], ids=["limit passed", "no time left"])
def test_the_texts_about_the_limit_are_cleaned_as_every_other(
    a_job_of_each_role, secrets, monkeypatch, waited
):
    """The one word of the job in them stands in for a secret here."""
    monkeypatch.setenv("SHISO_RECOVERY_KEY", "backup_run")

    def hangs(argv: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(argv, 1, output=b"backup_run")

    monkeypatch.setattr(subprocess, "run", hangs)
    with pytest.raises(Exception, match="limit") as failed:
        in_temporal(waited).run(runner("prune_activities").run_prune, "backup_run", True)
    assert "backup_run" not in str(failed.value) and "***" in str(failed.value)
    assert "backup_run" not in AuditEvent.objects.get(action=FAILED).detail["reason"]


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
    add_on_folder(tmp_path, "wrongrole", schedules=job("wrong_job", "backup"))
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


def test_a_schedules_file_that_does_not_load_names_the_module(add_module):
    add_module("brokenjobs", schedules="import nothing_of_that_name\n")
    with pytest.raises(ImproperlyConfigured, match="brokenjobs") as refused:
        scheduling.declared()
    assert "nothing_of_that_name" in str(refused.value)


OWN_WORKFLOW = (
    "from datetime import timedelta\n"
    "from base.scheduling import ScheduledJob\n"
    "SCHEDULES = [ScheduledJob('special', timedelta(days=1), 'OwnWorkflow', role='prune'{more})]\n"
)


@pytest.mark.parametrize("more", ["", ", command='tidy'"], ids=["no command", "own workflow"])
def test_a_role_with_a_secret_needs_a_command_or_the_job_would_never_run(add_module, more):
    """The prune worker serves the one workflow that runs a command, never a module's own."""
    add_module("neverrun", schedules=OWN_WORKFLOW.format(more=more))
    with pytest.raises(ImproperlyConfigured, match="neverrun") as refused:
        scheduling.declared()
    assert "special" in str(refused.value) and "prune()" in str(refused.value)


def test_a_refusal_says_how_to_start_shiso_again_and_blames_the_add_on(add_module, settings):
    """An update can bring a job whose name an installed add-on already uses. Then neither the web
    process nor `manage.py` starts, so the message is all there is to go by."""
    tidy = add_module("tidy", schedules=job("tidy_up"))
    newcore = add_module("newcore", core=True, schedules=job("tidy_up"))
    others = [m for m in settings.SHISO_MODULES if m not in (tidy, newcore)]
    for last_two in ([tidy, newcore], [newcore, tidy]):  # whichever loads last
        settings.SHISO_MODULES = [*others, *last_two]
        with pytest.raises(ImproperlyConfigured, match="newcore") as refused:
            scheduling.declared()
        said = str(refused.value)
        assert "remove the folder of the add-on tidy" in said
        assert "depends on it" in said and "SHISO_ADDONS_PATH" in said


WAYS_OUT = {
    "a role": {"schedules": job("wrong_job", "backup")},
    "schedules.py": {"schedules": "import nothing_of_that_name\n"},
    "jobs.py": {"jobs": "import nothing_of_that_name\n"},
    "jobs.py lists": {"jobs": "WORKFLOWS = [int]\nACTIVITIES = []\n"},
}


@pytest.mark.parametrize("files", WAYS_OUT.values(), ids=WAYS_OUT.keys())
def test_every_refusal_of_an_add_on_says_the_way_out(add_module, files):
    add_module("brokenone", **files)
    with pytest.raises(ImproperlyConfigured, match="remove the folder of the add-on brokenone"):
        scheduling.declared()
        collected()


def test_no_refusal_tells_anybody_to_remove_a_module_of_shiso(add_module):
    add_module("corebroken", core=True, schedules=job("wrong_job", "owner"))
    with pytest.raises(ImproperlyConfigured, match="corebroken") as refused:
        scheduling.declared()
    assert "remove" not in str(refused.value)


# how long a job may run -------------------------------------------------------------------------

TWO_HOURS = "limit=timedelta(hours=2)"


def in_temporal(waited: float = 0, **info: Any) -> ActivityEnvironment:
    """An attempt that starts `waited` seconds after Temporal first asked for the activity. The
    times are Temporal's own: its clock may be another than ours."""
    environment = ActivityEnvironment()
    first = datetime(2030, 1, 1, tzinfo=UTC)
    environment.info = replace(
        environment.info, scheduled_time=first, started_time=first + timedelta(seconds=waited)
    )
    return environment


def given_to_the_activity(monkeypatch, *args: Any) -> dict[str, Any]:
    """What `PruneWorkflow` asks Temporal for."""
    seen: dict[str, Any] = {}

    async def execute_activity(name: str, **kwargs: Any) -> str:
        seen.update(kwargs)
        return "ok"

    monkeypatch.setattr(workflow, "execute_activity", execute_activity)
    asyncio.run(runner("prune").PruneWorkflow().run(*args))
    return seen


@pytest.mark.parametrize("kind", ["prune", "command_job"])
def test_command_activity_and_workflow_follow_the_one_limit(add_module, monkeypatch, kind):
    add_module("slowjob", schedules=job("slow_job", kind=kind, more=TWO_HOURS))
    declared = scheduling.declared()[-1]
    assert declared.args == ("slow_job", False, 7200)
    assert declared.timeout == timedelta(hours=2, minutes=11)
    seen = given_to_the_activity(monkeypatch, *declared.args)
    assert seen["args"] == ["slow_job", False, 7200]
    assert seen["start_to_close_timeout"] == timedelta(hours=2, minutes=1)
    assert seen["heartbeat_timeout"] == timedelta(minutes=1)
    assert seen["retry_policy"].maximum_attempts == 3


def test_a_run_from_before_the_upgrade_keeps_its_two_arguments_and_29_minutes(monkeypatch):
    seen = given_to_the_activity(monkeypatch, "prune_sessions", False)
    assert seen["args"] == ["prune_sessions", False]
    assert seen["start_to_close_timeout"] == timedelta(minutes=30)


@committed
@pytest.mark.parametrize(
    ("args", "waited", "seconds"),
    [
        ((), 0, 29 * 60),  # an older run of a job that now declares more: its activity ends at 30
        ((7200,), 0, 7200),
        ((7200,), 7000, 200),  # started again after a killed worker: the time that is left
        ((10**9,), 0, 7200),  # the declaration is the most, whatever the caller says
    ],
)
def test_a_command_gets_the_time_that_is_left_of_its_limit(
    add_module, monkeypatch, args, waited, seconds
):
    add_module("slowjob", schedules=job("slow_job", more=TWO_HOURS))
    given: list[float] = []

    def run(argv: Any, *, timeout: float, **kwargs: Any) -> SimpleNamespace:
        given.append(timeout)
        return SimpleNamespace(returncode=0, stdout="done", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    in_temporal(waited).run(runner("prune_activities").run_plain_prune, "slow_job", False, *args)
    assert given == [seconds]


@committed
def test_a_job_started_again_with_no_time_left_is_recorded_as_failed(spawned):
    with pytest.raises(Exception, match="limit") as failed:
        in_temporal(29 * 60).run(
            runner("prune_activities").run_plain_prune, "prune_sessions", False
        )
    assert failed.value.non_retryable  # type: ignore[attr-defined]
    assert spawned.calls == []
    assert AuditEvent.objects.get(action=FAILED).detail["command"] == "prune_sessions"


@committed
def test_a_running_command_gives_a_sign_of_life_that_says_nothing(monkeypatch):
    activities = runner("prune_activities")
    monkeypatch.setattr(runner("errors"), "BEAT_SECONDS", 0.05)
    beats: list[tuple[Any, ...]] = []

    def run(argv: Any, **kwargs: Any) -> SimpleNamespace:
        end = time.monotonic() + 10
        while len(beats) < 3 and time.monotonic() < end:
            time.sleep(0.01)
        return SimpleNamespace(returncode=0, stdout="done", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    environment = in_temporal()

    def beat(*details: Any) -> None:
        beats.append(details)
        if len(beats) == 1:
            raise TimeoutError  # the worker was busy for too long; the next one counts again

    environment.on_heartbeat = beat
    environment.run(activities.run_plain_prune, "prune_sessions", False)
    ended = len(beats)
    time.sleep(0.3)
    assert ended >= 3 and set(beats) == {()} and len(beats) == ended  # it stops with the command


@committed
def test_a_run_temporal_gave_up_is_still_recorded_as_it_ended(monkeypatch):
    """A lost sign of life does not stop the command, so what it did stays the truth."""
    activities = runner("prune_activities")
    monkeypatch.setattr(runner("errors"), "BEAT_SECONDS", 0.05)

    def run(argv: Any, **kwargs: Any) -> SimpleNamespace:
        for _ in range(30):
            time.sleep(0.01)
        return SimpleNamespace(returncode=0, stdout="done", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    environment = in_temporal()
    environment.on_heartbeat = lambda *details: environment.cancel()
    assert environment.run(activities.run_plain_prune, "prune_sessions", False) == "done"
    assert not AuditEvent.objects.filter(action=FAILED).exists()


SLOW = """
import os, time
from pathlib import Path

def run(*, batch_size, dry_run):
    begun = Path(os.environ["BEGUN"])
    if begun.exists():
        return 1
    begun.write_text(str(os.getpid()))
    time.sleep(600)
"""


@committed
@pytest.mark.integration
def test_a_job_whose_worker_is_killed_runs_again_within_three_minutes(tmp_path):
    add_on_folder(
        tmp_path, "slowjob", work=SLOW,
        schedules=job("slow_job", more=f"{TWO_HOURS}, run='slowjob.work.run'"),
    )  # fmt: skip
    begun, queues = tmp_path / "begun", runner("queues")
    env = dispatcher_env(
        SHISO_ADDONS_PATH=str(tmp_path), SHISO_LOAD_ADDONS="all", SHISO_PRUNE_SCHEDULES="0",
        SHISO_DISCOVERY_SCHEDULE="0", SHISO_COMMAND_SCHEDULES="0", BEGUN=str(begun),
    )  # fmt: skip

    def worker() -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [sys.executable, "manage.py", "run_worker"], cwd=PLATFORM_DIR, env=env
        )

    running = worker()
    try:
        handle = run_async(
            temporal().start_workflow(
                "PruneWorkflow", args=["slow_job", False, 7200], id=queues.schedule_id("slow-job"),
                task_queue=queues.TASK_QUEUE, execution_timeout=timedelta(hours=2, minutes=11),
            )
        )  # fmt: skip
        end = time.monotonic() + 90
        while not (begun.exists() and begun.read_text()):
            assert time.monotonic() < end, "the job never began"
            time.sleep(0.5)
        running.kill()
        running.wait()
        running, returned = worker(), time.monotonic()
        assert run_async(handle.result())
        assert time.monotonic() - returned < 180
        assert runner("runs").last_success("shiso-slow-job")
    finally:
        running.kill()
        running.wait()
        if begun.exists():  # the command of the killed worker went on
            os.kill(int(begun.read_text()), signal.SIGKILL)


# the event of a job that fails ------------------------------------------------------------------


@committed
def test_a_job_that_names_its_own_event_writes_that_one(add_module, spawned):
    AuditEventType.objects.create(action="tidy.failed", detail_keys=["command", "reason"])
    forget_detail_keys()  # as a process that starts with the module's data in place
    add_module(
        "tidy", schedules=job("tidy_up", kind="command_job", more="failed_action='tidy.failed'")
    )
    spawned.answer |= {"returncode": 1, "stderr": "boom"}
    with pytest.raises(Exception, match="boom"):
        runner("prune_activities").run_plain_prune("tidy_up", False)
    event = AuditEvent.objects.get(action="tidy.failed")
    assert event.detail["command"] == "tidy_up" and "boom" in event.detail["reason"]
    assert AuditEvent.objects.filter(outcome=AuditEvent.Outcome.FAILED).count() == 1


@committed
def test_the_event_of_every_job_is_declared_and_keeps_the_command_and_the_reason():
    """An undeclared event would be written without a word about what failed."""
    kept = {t.action: set(t.detail_keys) for t in AuditEventType.objects.all()}
    lacking = [
        f"{one.owner_module}: {one.id} names {one.failed_action}"
        for one in scheduling.prune_jobs()
        if not {"command", "reason"} <= kept.get(one.failed_action, set())
    ]
    assert lacking == []


# scheduled work on Attention --------------------------------------------------------------------


@pytest.mark.django_db
def test_only_an_administrator_learns_that_scheduled_work_stopped(last_run):
    last_run(timedelta(hours=4))
    boss = make_admin()
    everything = make_user("holds-everything")
    for capability, levels in LEVELS.items():
        if "all" in levels:
            PersonCapability.objects.create(user=everything, capability=capability, level="all")
    machine = create_service_account(boss, boss, "ci")
    for user in (everything, machine, make_user("nobody")):
        assert attention(user) == [] and attention(user, search="scheduled") == []
    for path in ("", "?search=scheduled"):
        assert APIClient().get(f"/api/v1/attention{path}").status_code == 403
    assert len(attention(boss)) == 1 and len(attention(boss, search="scheduled")) == 1
    assert len(attention(boss, search="not running")) == 1


@pytest.mark.django_db
def test_the_line_says_since_when_and_opens_the_failed_runs(last_run):
    last_run(timedelta(hours=4))
    (row,) = attention(make_admin())
    assert (row["status"], row["label"]) == ("Not running", "Scheduled work")
    assert row["route"] == "/audit-log?filter=failed"
    age = timezone.now() - datetime.fromisoformat(row["raised_at"])
    assert timedelta(hours=4) <= age < timedelta(hours=4, minutes=5)


@pytest.mark.django_db
def test_with_no_job_switched_on_nothing_shows(last_run, settings):
    last_run(timedelta(hours=4))
    settings.SHISO_MODULES = [m for m in settings.SHISO_MODULES if m.name == "base"]
    settings.SHISO_PRUNE_SCHEDULES = settings.SHISO_COMMAND_SCHEDULES = False
    assert attention(make_admin()) == []


@pytest.mark.django_db
def test_a_clock_that_ran_ahead_does_not_hide_the_line(last_run):
    last_run(-timedelta(days=1))
    assert attention(make_admin()) == []  # the time counts from now on
    assert runner("runs").any_job_since() <= timezone.now()


@pytest.mark.django_db
def test_an_installation_with_only_a_daily_job_waits_three_days(
    last_run, settings, add_module, monkeypatch
):
    """A job with a workflow of its own does not say when it ran, so it does not count here."""
    from base import schedules

    daily = [j for j in schedules.SCHEDULES if j.every >= timedelta(days=1)]  # not the mail queue
    monkeypatch.setattr(schedules, "SCHEDULES", daily)
    settings.SHISO_MODULES = [m for m in settings.SHISO_MODULES if m.name == "base"]
    settings.SHISO_PRUNE_SCHEDULES = False
    add_module("tidy", schedules=job("tidy_up", kind="command_job"))
    last_run(timedelta(hours=71))
    assert attention(make_admin()) == []
    last_run(timedelta(hours=73))
    assert len(attention(make_admin("second"))) == 1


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
        "RescanWorkflow", "SourceFetchWorkflow", "SourceLaneWorkflow", "SourceMinuteWorkflow",
        "SourceVerifyWorkflow", "DeployCheckWorkflow",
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
    assert len(base) == 8 and base < everything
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
