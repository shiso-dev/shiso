"""P3, R5 (audit MW-05): the schedules on the Temporal server equal the jobs the modules declare
in their `schedules.py`. A job that is removed or switched off is deleted, a changed job is
updated (keeping the state an operator gave it), and schedules that are not ours are left alone.
Unit tests against a fake schedule client; the interface is `worker.reconcile_schedules(client)`,
which `worker.serve()` calls once at start."""

import dataclasses
from collections.abc import Iterable

import pytest
from temporalio.client import Schedule, ScheduleState

from base import scheduling
from base.runner import worker
from fleet.operations.dispatch import TASK_QUEUE
from workflows.tests.worker_fakes import FakeClient, enabled_jobs, run_serve, stale

FOREIGN = "other-app-nightly"
ORPHAN = f"{TASK_QUEUE}:shiso-job-of-a-removed-module"


def sid(job: scheduling.ScheduledJob) -> str:
    return f"{TASK_QUEUE}:{job.id}"


def built(jobs: Iterable[scheduling.ScheduledJob]) -> dict[str, Schedule]:
    return {sid(job): worker.build_schedule(job) for job in jobs}


@pytest.fixture(autouse=True)
def switches(settings):
    settings.SHISO_DISCOVERY_SCHEDULE = True
    settings.SHISO_PRUNE_SCHEDULES = True
    settings.SHISO_COMMAND_SCHEDULES = True


async def reconcile(client: FakeClient) -> None:
    await worker.reconcile_schedules(client)  # type: ignore[arg-type]


def test_after_reconciling_the_server_holds_exactly_the_enabled_declared_jobs():
    import asyncio

    jobs = enabled_jobs()
    assert jobs
    first = built(jobs)[sid(jobs[0])]
    client = FakeClient({ORPHAN: first, FOREIGN: first, sid(jobs[0]): first})
    asyncio.run(reconcile(client))
    assert set(client.schedules) == {sid(job) for job in jobs} | {FOREIGN}
    assert client.schedules[FOREIGN] is first  # not ours: untouched
    assert ORPHAN not in client.schedules


def test_a_job_that_is_switched_off_is_removed_not_left_running(settings):
    import asyncio

    every = built(enabled_jobs())
    settings.SHISO_PRUNE_SCHEDULES = False
    settings.SHISO_COMMAND_SCHEDULES = False
    settings.SHISO_DISCOVERY_SCHEDULE = False
    settings.SHISO_LEASE_SWEEP_SCHEDULE = False
    client = FakeClient(every)
    asyncio.run(reconcile(client))
    assert set(client.schedules) == {sid(job) for job in enabled_jobs()}
    assert not set(client.schedules) & {sid(job) for job in scheduling.declared() if job.enabled_by}


def test_every_changed_job_is_updated_to_its_declaration():
    import asyncio

    expected = built(enabled_jobs())
    client = FakeClient({schedule_id: stale(s) for schedule_id, s in expected.items()})
    asyncio.run(reconcile(client))
    assert client.schedules == expected


def test_an_update_keeps_the_state_an_operator_set():
    import asyncio

    expected = built(enabled_jobs())
    paused = ScheduleState(paused=True, note="paused by an operator")
    client = FakeClient(
        {i: dataclasses.replace(stale(s), state=paused) for i, s in expected.items()}
    )
    asyncio.run(reconcile(client))
    for schedule_id, schedule in expected.items():
        assert client.schedules[schedule_id] == dataclasses.replace(schedule, state=paused)


def test_reconciling_twice_changes_nothing_the_second_time():
    import asyncio

    client = FakeClient()
    asyncio.run(reconcile(client))
    first = dict(client.schedules)
    asyncio.run(reconcile(client))
    assert client.schedules == first and set(first) == {sid(job) for job in enabled_jobs()}


def test_the_main_worker_reconciles_at_start(monkeypatch):
    jobs = enabled_jobs()
    start = built(jobs)
    client = FakeClient({ORPHAN: start[sid(jobs[0])], **{i: stale(s) for i, s in start.items()}})
    run_serve(worker, monkeypatch, client)
    assert client.schedules == start
