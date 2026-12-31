"""P3 (audit MW-10, MW-11): schedules and queues belong to one installation, and each worker's
workflow and activity lists are declared in one place.

Interface these tests fix:
- a schedule id is `f"{TASK_QUEUE}:{job.id}"` (TASK_QUEUE from `SHISO_TASK_QUEUE`);
- the prune queue is derived from the same setting, with no fixed name in code;
- `worker.WORKFLOWS` / `worker.ACTIVITIES` and `prune_worker.WORKFLOWS` / `prune_worker.ACTIVITIES`
  are what each `serve()` hands to its Worker.
"""

import asyncio
import dataclasses
import os
import subprocess
import sys

import pytest
from temporalio import workflow as temporal_workflow
from temporalio.client import Schedule
from temporalio.service import RPCError, RPCStatusCode

from base import scheduling
from base.runner import prune_activities, prune_worker, worker
from base.tests.environment import PLATFORM_DIR
from fleet.operations.dispatch import TASK_QUEUE as MAIN_QUEUE
from workflows.tests.worker_fakes import FakeClient, FakeHandle, enabled_jobs, run_serve


@pytest.fixture(autouse=True)
def switches(settings):
    settings.SHISO_DISCOVERY_SCHEDULE = True
    settings.SHISO_PRUNE_SCHEDULES = True


def reconcile(client: FakeClient) -> None:
    asyncio.run(worker.reconcile_schedules(client))  # type: ignore[arg-type]


def sample() -> Schedule:
    return worker.build_schedule(enabled_jobs()[0])


# MW-11 ------------------------------------------------------------------------------------


def test_every_schedule_id_carries_the_queue_of_this_installation():
    client = FakeClient()
    reconcile(client)
    assert {i for i in client.schedules} == {f"{MAIN_QUEUE}:{job.id}" for job in enabled_jobs()}


def on_queue(queue: str) -> Schedule:
    schedule = sample()
    action = dataclasses.replace(schedule.action, task_queue=queue)  # type: ignore[type-var]
    return dataclasses.replace(schedule, action=action)


def test_a_schedule_of_another_installation_on_the_namespace_is_left_alone():
    other = {
        "shiso-lease-sweep": on_queue("another-queue"),  # an unscoped id that is not ours
        f"{MAIN_QUEUE}-other:shiso-lease-sweep": sample(),  # a queue that merely starts like ours
        "another-queue:shiso-lease-sweep": sample(),
    }
    client = FakeClient(other)
    reconcile(client)
    assert set(other) <= set(client.schedules)
    assert all(client.schedules[i] is other[i] for i in other)


@pytest.mark.parametrize("queue", [MAIN_QUEUE, prune_worker.TASK_QUEUE], ids=["main", "prune"])
def test_a_schedule_with_a_bare_id_on_one_of_our_queues_is_deleted_and_the_prefixed_one_created(
    queue,
):
    bare = {"shiso-lease-sweep": on_queue(queue), "shiso-prune-sessions": on_queue(queue)}
    client = FakeClient(bare)
    reconcile(client)
    assert not set(bare) & set(client.schedules)
    assert set(client.schedules) == {f"{MAIN_QUEUE}:{job.id}" for job in enabled_jobs()}
    assert set(client.created) == set(client.schedules)


def test_a_schedule_of_this_installation_that_is_no_longer_declared_is_deleted():
    gone = f"{MAIN_QUEUE}:shiso-job-of-a-removed-module"
    client = FakeClient({gone: sample()})
    reconcile(client)
    assert gone not in client.schedules


def test_a_delete_that_finds_the_schedule_gone_counts_as_done():
    class Gone(FakeHandle):
        async def delete(self) -> None:
            await super().delete()
            raise RPCError("schedule not found", RPCStatusCode.NOT_FOUND, b"")

    class Racing(FakeClient):
        def get_schedule_handle(self, schedule_id: str) -> FakeHandle:
            return Gone(self, schedule_id)

    gone = f"{MAIN_QUEUE}:shiso-job-of-a-removed-module"
    client = Racing({gone: sample()})
    reconcile(client)  # must not raise
    assert gone not in client.schedules


def test_the_main_worker_does_not_delete_foreign_schedules_at_start(monkeypatch):
    foreign = {"shiso-someone-elses-job": sample()}
    client = FakeClient(foreign)
    run_serve(worker, monkeypatch, client)
    assert "shiso-someone-elses-job" in client.schedules


# the prune queue ----------------------------------------------------------------------------


def _prune_queue_under(queue: str) -> str:
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "shiso.settings", "SHISO_TASK_QUEUE": queue}
    code = (
        "import django; django.setup(); from base.runner.prune import TASK_QUEUE; print(TASK_QUEUE)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=PLATFORM_DIR, env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr[-800:]
    return done.stdout.strip().splitlines()[-1]


def test_the_prune_queue_follows_the_task_queue_setting():
    a, b = _prune_queue_under("installation-aaa"), _prune_queue_under("installation-bbb")
    assert "installation-aaa" in a and "installation-bbb" in b and a != b
    assert a != "installation-aaa"  # not the main queue: the prune password stays out of it


def test_no_fixed_prune_queue_name_is_left_in_code():
    from base.runner import prune

    assert "shiso-prune-v1" not in open(prune.__file__, encoding="utf-8").read()
    assert MAIN_QUEUE in prune_worker.TASK_QUEUE


# MW-10 ----------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_each_worker_is_built_from_its_declared_lists(monkeypatch, settings):
    monkeypatch.setenv("SHISO_PRUNE_DB_PASSWORD", "x")
    monkeypatch.setenv("SHISO_RECOVERY_KEY", "x")
    (main,) = run_serve(worker, monkeypatch, FakeClient())
    (prune,) = run_serve(prune_worker, monkeypatch, FakeClient())
    assert main.kwargs["workflows"] == worker.WORKFLOWS
    assert main.kwargs["activities"] == worker.ACTIVITIES
    assert prune.kwargs["workflows"] == prune_worker.WORKFLOWS
    assert prune.kwargs["activities"] == prune_worker.ACTIVITIES


def test_every_declared_job_runs_a_workflow_the_main_or_prune_worker_registers():
    names = {w.__name__ for w in [*worker.WORKFLOWS, *prune_worker.WORKFLOWS]}
    assert {job.workflow for job in scheduling.declared()} <= names


def test_the_owner_prune_is_on_the_prune_worker_only():
    assert prune_activities.run_prune in prune_worker.ACTIVITIES
    assert prune_activities.run_prune not in worker.ACTIVITIES


def test_the_plain_prune_is_on_the_main_worker_only():
    assert prune_activities.run_plain_prune in worker.ACTIVITIES
    assert prune_activities.run_plain_prune not in prune_worker.ACTIVITIES


# MW-12 ----------------------------------------------------------------------------------------


def activity_call(monkeypatch: pytest.MonkeyPatch, job: scheduling.ScheduledJob) -> dict:  # type: ignore[type-arg]
    """The arguments PruneWorkflow passes to its activity for this job."""
    from base.runner import prune

    seen: dict = {}  # type: ignore[type-arg]

    async def execute_activity(name: str, **kwargs: object) -> str:
        seen.update(kwargs)
        return "ok"

    monkeypatch.setattr(temporal_workflow, "execute_activity", execute_activity)
    asyncio.run(prune.PruneWorkflow().run(*job.args))  # type: ignore[arg-type]
    return seen


@pytest.mark.parametrize("job", scheduling.prune_jobs(), ids=lambda j: j.id)
def test_the_workflow_timeout_exceeds_the_activity_timeout_by_five_minutes(monkeypatch, job):
    from datetime import timedelta

    activity = activity_call(monkeypatch, job)["start_to_close_timeout"]
    timeout = worker.build_schedule(job).action.execution_timeout  # type: ignore[attr-defined]
    assert timeout >= activity + timedelta(minutes=5)


@pytest.mark.parametrize("job", scheduling.prune_jobs(), ids=lambda j: j.id)
def test_a_failing_prune_command_is_not_retried_and_other_errors_at_most_three_times(
    monkeypatch, job
):
    retry = activity_call(monkeypatch, job)["retry_policy"]
    assert "CommandError" in retry.non_retryable_error_types
    assert 0 < retry.maximum_attempts <= 3
