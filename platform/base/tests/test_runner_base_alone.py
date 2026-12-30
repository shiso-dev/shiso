"""Scheduled work on a SHISO with only `base`: both workers start, make base's own jobs and run each
of them to its end.

Run with `--ds=tests.base_only_settings` and a database name of its own. Under every other settings
file these tests are skipped.
"""

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from base import scheduling
from base.accounts.models import ExternalId
from base.audit.models import AuditEvent, AuditEventType

from .environment import PLATFORM_DIR
from .invitations_grants_helpers import make_admin
from .outbox_helpers import dispatcher_env, run_async, temporal
from .runner_helpers import (
    Spawned,
    attention,
    loaded_by,
    of_the_workers,
    runner,
    web_process,
)
from .runner_helpers import last_run as last_run
from .runner_helpers import secrets as secrets
from .runner_helpers import spawned as spawned

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.base_only_settings",
        reason="only tests.base_only_settings loads base alone",
    ),
]
FAILED = "retention.prune_failed"
COMMAND_FAILED = "schedule.command_failed"  # of a job that is no prune
NO_PRUNES = {"backup_storage_look", "mail_send_queue"}
JOBS = {
    *NO_PRUNES,
    "prune_idempotency_keys",
    "prune_sessions",
    "prune_expired_rows",
    "prune_server_errors",
    "prune_audit_events",
    "prune_mail_queue",
}


@pytest.fixture(autouse=True)
def switches(settings):
    settings.SHISO_PRUNE_SCHEDULES = True


def test_base_brings_its_jobs_and_what_both_workers_need_to_run_them():
    worker, prune_worker = runner("worker"), runner("prune_worker")
    made = [worker.build_schedule(one).action for one in scheduling.declared()]
    assert {action.args[0] for action in made} == JOBS and len(made) == len(JOBS)
    for one in (worker, prune_worker):
        assert [w.__name__ for w in one.WORKFLOWS] == ["PruneWorkflow"]
    activities = runner("prune_activities")
    assert worker.ACTIVITIES == [activities.run_plain_prune]
    assert prune_worker.ACTIVITIES == [activities.run_prune]


def test_a_job_that_fails_is_recorded_under_a_type_base_brings(spawned: Spawned, secrets):
    spawned.answer |= {"returncode": 1, "stderr": "boom"}
    for command in sorted(JOBS):
        with pytest.raises(Exception, match="boom"):
            runner("prune_activities").run_prune(command, True)
    for action, jobs in ((FAILED, JOBS - NO_PRUNES), (COMMAND_FAILED, NO_PRUNES)):
        found = AuditEvent.objects.filter(action=action, detail__reason__icontains="boom")
        assert {event.detail["command"] for event in found} == jobs and len(found) == len(jobs)
        kind = AuditEventType.objects.get(action=action)
        ours = ExternalId.objects.get(model="audit.AuditEventType", res_id=str(kind.pk))
        assert ours.module == "base"


def test_the_web_and_the_live_process_load_no_temporal_and_no_modules_work():
    assert of_the_workers(loaded_by(web_process(make_admin()))) == set()
    live = loaded_by("import shiso.asgi", SHISO_URLCONF="shiso.live_urls")
    assert "shiso.live_urls" in live and of_the_workers(live) == set()


# somebody sees when it stops -------------------------------------------------------------------


@pytest.mark.parametrize("lost", ["everything", "a lost entry"])
def test_three_hours_without_a_good_run_show_on_attention_until_the_next(last_run, lost, secrets):
    """No worker runs here. When no job ever ran, or the cache lost its entries, the time counts
    from the first look: never a false alarm."""
    boss = make_admin()
    last_run(timedelta(days=30))
    cache.clear() if lost == "everything" else last_run(None)
    assert attention(boss) == [] and attention(boss) == []
    began = cache.get(runner("runs").ANY_JOB)
    assert timezone.now() - began < timedelta(minutes=1)
    for age, shown in ((timedelta(hours=1), 0), (timedelta(hours=3), 1), (timedelta(days=9), 1)):
        last_run(age)
        assert len(attention(boss)) == shown, age


def test_the_next_good_run_takes_the_line_away(last_run, spawned: Spawned):
    boss = make_admin()
    last_run(timedelta(hours=5))
    assert len(attention(boss)) == 1
    runner("prune_activities").run_plain_prune("prune_sessions", False)
    assert attention(boss) == []


# against a real Temporal ------------------------------------------------------------------------


def wait_for(found: Any, what: str) -> Any:
    end = time.monotonic() + 90
    while not (value := found()):
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.5)
    return value


@pytest.fixture
def workers() -> Iterator[dict[str, str]]:
    """Both workers, each with only the secrets its container holds. The database has the rights of
    the real role script."""
    root = PLATFORM_DIR.parent
    password = os.environ["SHISO_TEST_PRUNE_DB_PASSWORD"]
    database = connection.settings_dict["NAME"]
    roles = subprocess.run(
        ["sh", str(root / "deploy" / "dev" / "postgres-init" / "02-shiso-roles.sh")],
        env=dict(os.environ) | {
            "PGHOST": os.environ["SHISO_DB_HOST"],
            "PGPORT": os.environ.get("SHISO_DB_PORT", "5432"),
            "SHISO_PLATFORM_DB": database, "SHISO_PRUNE_DB_PASSWORD": password,
        },
        capture_output=True, text=True,
    )  # fmt: skip
    assert roles.returncode == 0, roles.stderr
    on = dispatcher_env(SHISO_PRUNE_SCHEDULES="1", SHISO_COMMAND_SCHEDULES="1")
    env = {k: v for k, v in on.items() if not k.startswith("SHISO_MIGRATE_")}
    started = [
        subprocess.Popen([sys.executable, "manage.py", command], cwd=PLATFORM_DIR, env=env | more)
        for command, more in (
            ("run_worker", {}),
            ("run_prune_worker", {"SHISO_PRUNE_DB_PASSWORD": password}),
        )
    ]
    yield env
    for process in started:
        process.kill()
        process.wait(timeout=30)
    client = temporal()
    for job in scheduling.declared():
        try:
            run_async(client.get_schedule_handle(runner("queues").schedule_id(job.id)).delete())
        except Exception:  # never made
            pass


@pytest.mark.integration
def test_a_run_from_before_the_upgrade_and_each_job_of_base_end_well(workers):
    queues = runner("queues")
    # started as the schedules did before the move: by name, with the two plain arguments
    old = run_async(
        temporal().start_workflow(
            "PruneWorkflow", args=["prune_sessions", False], id=queues.schedule_id("older-run"),
            task_queue=queues.TASK_QUEUE, execution_timeout=timedelta(minutes=2),
        )
    )  # fmt: skip
    assert run_async(old.result())
    from base.runner import runs

    for job in scheduling.declared():
        handle = temporal().get_schedule_handle(queues.schedule_id(job.id))

        def trigger(handle: Any = handle) -> bool:
            try:
                run_async(handle.trigger())
            except Exception:  # the worker makes it a moment after its start
                return False
            return True

        wait_for(trigger, f"the schedule of {job.id}")
        wait_for(lambda job=job: runs.last_success(job.id), f"a good run of {job.id}")
    assert not AuditEvent.objects.filter(action__in=[FAILED, COMMAND_FAILED]).exists()

    async def ours() -> set[str]:
        found = await temporal().list_schedules()
        return {s.id async for s in found if s.id.startswith(queues.schedule_id(""))}

    assert run_async(ours()) == {queues.schedule_id(job.id) for job in scheduling.declared()}
