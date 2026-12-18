"""Fakes for the worker tests: a Temporal client that keeps its schedules in a dict, and a Worker
that only records how it was built. `run_serve` runs a module's `serve()` against them and cancels
it once the worker is polling (a real `serve` waits for SIGTERM, so no signal is sent here)."""

import asyncio
import dataclasses
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from django.conf import settings
from temporalio.client import Schedule, ScheduleAlreadyRunningError

from base import scheduling


def enabled(job: scheduling.ScheduledJob) -> bool:
    return not job.enabled_by or bool(getattr(settings, job.enabled_by))


def enabled_jobs() -> list[scheduling.ScheduledJob]:
    return [job for job in scheduling.declared() if enabled(job)]


class FakeHandle:
    def __init__(self, client: "FakeClient", schedule_id: str) -> None:
        self.client, self.id = client, schedule_id

    async def update(self, updater: Callable[[Any], Any]) -> None:
        current = SimpleNamespace(schedule=self.client.schedules[self.id])
        result = updater(SimpleNamespace(description=current))
        if result is not None:
            self.client.schedules[self.id] = result.schedule

    async def delete(self) -> None:
        del self.client.schedules[self.id]

    async def describe(self) -> Any:
        return SimpleNamespace(schedule=self.client.schedules[self.id])


class FakeClient:
    def __init__(self, schedules: dict[str, Schedule] | None = None) -> None:
        self.schedules = dict(schedules or {})
        self.created: list[str] = []

    @classmethod
    async def connect(cls, *args: Any, **kwargs: Any) -> "FakeClient":
        return cls.current

    current: "FakeClient"

    async def create_schedule(self, schedule_id: str, schedule: Schedule) -> FakeHandle:
        if schedule_id in self.schedules:
            raise ScheduleAlreadyRunningError()
        self.schedules[schedule_id] = schedule
        self.created.append(schedule_id)
        return FakeHandle(self, schedule_id)

    def get_schedule_handle(self, schedule_id: str) -> FakeHandle:
        return FakeHandle(self, schedule_id)

    async def list_schedules(self, *args: Any, **kwargs: Any) -> Any:
        async def items() -> Any:
            for schedule_id in list(self.schedules):
                yield SimpleNamespace(id=schedule_id)

        return items()


class FakeWorker:
    built: list["FakeWorker"] = []

    def __init__(self, client: Any, **kwargs: Any) -> None:
        self.kwargs = kwargs
        FakeWorker.built.append(self)

    async def __aenter__(self) -> "FakeWorker":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


def run_serve(module: Any, monkeypatch: Any, client: FakeClient) -> list[FakeWorker]:
    """Run `module.serve()` against the fakes; returns the workers it built."""
    FakeClient.current = client
    FakeWorker.built = []
    monkeypatch.setattr(module, "Client", FakeClient)
    monkeypatch.setattr(module, "Worker", FakeWorker)

    async def go() -> None:
        try:
            await asyncio.wait_for(module.serve(), 1.5)
        except TimeoutError:
            pass  # polling: what a running worker does

    asyncio.run(go())
    return list(FakeWorker.built)


def activity_names(worker: FakeWorker) -> set[str]:
    from temporalio import activity

    return {
        str(activity._Definition.must_from_callable(a).name) for a in worker.kwargs["activities"]
    }


def activity_named(worker: FakeWorker, name: str) -> Callable[..., Any] | None:
    from temporalio import activity

    for fn in worker.kwargs["activities"]:
        if activity._Definition.must_from_callable(fn).name == name:
            return fn  # type: ignore[no-any-return]
    return None


def stale(schedule: Schedule) -> Schedule:
    """The same schedule with another interval, as an older version of a job would have left it."""
    from datetime import timedelta

    from temporalio.client import ScheduleIntervalSpec, ScheduleSpec

    spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(seconds=7))])
    return dataclasses.replace(schedule, spec=spec)
