"""The minute and its lanes on a real Temporal, with activities that only write down their names."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from base.runner.queues import BACKGROUND_QUEUE, TASK_QUEUE, schedule_id
from base.runner.worker import WORKFLOWS

pytestmark = pytest.mark.integration
SLOW, DIES = 1, 2
MINUTE, LANE = "SourceMinuteWorkflow", "SourceLaneWorkflow"


class Fakes:
    def __init__(self, due: list[int]) -> None:
        self.waiting, self.answered = list(due), asyncio.Event()
        self.done: list[tuple[str, int]] = []

    @activity.defn(name="source_due")
    async def due(self) -> int:
        return len(self.waiting)

    @activity.defn(name="source_claim")
    async def claim(self) -> dict[str, int] | None:
        return {"repository": self.waiting.pop(0), "seconds": 30} if self.waiting else None

    @activity.defn(name="source_look")
    async def look(self, repository: int) -> None:
        self.done.append(("look", repository))
        if repository == SLOW:
            await self.answered.wait()
        if repository == DIES:
            raise ApplicationError("gone")

    @activity.defn(name="source_let_go")
    async def let_go(self, repository: int) -> None:
        self.done.append(("let_go", repository))

    @activity.defn(name="source_forget")
    async def forget(self) -> None:
        self.done.append(("forget", 0))

    def all(self) -> list[Any]:
        return [self.due, self.claim, self.look, self.let_go, self.forget]


def named(name: str) -> list[Any]:
    return [one for one in WORKFLOWS if one.__name__ == name]


async def scenario() -> list[tuple[str, int]]:
    client = await Client.connect(settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE)
    fakes, lanes = Fakes([SLOW, DIES, 3]), range(3)

    async def minute(name: str) -> None:
        await client.execute_workflow(
            MINUTE, id=schedule_id(name), task_queue=TASK_QUEUE,
            execution_timeout=timedelta(seconds=40),
        )  # fmt: skip

    async with (
        Worker(client, task_queue=TASK_QUEUE, workflows=named(MINUTE),
               activities=fakes.all()),
        Worker(client, task_queue=BACKGROUND_QUEUE, workflows=named(LANE),
               activities=fakes.all()),
    ):  # fmt: skip
        await minute("source-test-1")  # ends although one look has no answer yet
        fakes.waiting += [4, 5, 6]
        await minute("source-test-2")  # and does not mind the lane that still runs
        assert not fakes.answered.is_set()
        fakes.answered.set()
        for lane in lanes:
            await client.get_workflow_handle(schedule_id(f"shiso-source-lane-{lane}")).result()
    return fakes.done


def test_a_slow_look_holds_up_its_lane_only_and_a_dead_one_is_let_go() -> None:
    done = asyncio.run(asyncio.wait_for(scenario(), 90))
    looked = [repository for what, repository in done if what == "look"]
    assert sorted(looked) == [1, 2, 3, 4, 5, 6]  # each once
    assert [repository for what, repository in done if what == "let_go"] == [DIES]
    # Once for each minute; the schedule itself can add one, when another test has left it there.
    assert done.count(("forget", 0)) >= 2
