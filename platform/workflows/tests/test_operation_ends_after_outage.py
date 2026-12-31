"""An operation comes to an end: after the database was away, and when its turn never comes.

The real workflows and the dev Temporal, with stand-ins for the activities. Nothing waits
in real time: a stand-in that fails asks to be tried again at once and adds the pause its retry
policy would have made to a clock of its own, and the workflow's gaps and limit are made small."""

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from base.runner.names import NON_RETRYABLE
from base.runner.worker import WORKFLOWS
from workflows import operation
from workflows.discovery import HostDiscoveryWorkflow

pytestmark = pytest.mark.integration
OUTAGE = 240.0  # seconds
BOUND = 30  # seconds a run may take here before it counts as never ending
# by name: this module does not depend on the one that brings it
SOURCE_VERIFY = next(w for w in WORKFLOWS if w.__name__ == "SourceVerifyWorkflow")


class Activities:
    """`away`: how long the database is gone, from the first call of the activity `at` on."""

    def __init__(self, away: float = 0, broken: bool = False, at: str = "run_action") -> None:
        self.away, self.broken, self.at, self.clock = away, broken, at, 0.0
        self.gone, self.longest = False, timedelta(0)
        self.finished: list[tuple[str, str]] = []

    def _reach_database(self) -> None:
        self.gone = self.gone or activity.info().activity_type == self.at
        if not self.gone or self.clock >= self.away:
            return
        # the pause of both policies before the next try: 1 s, doubled, at most 30 s
        self.clock += min(2.0 ** (activity.info().attempt - 1), 30.0)
        raise ApplicationError("database is away", next_retry_delay=timedelta(milliseconds=1))

    @activity.defn(name="load_authority")
    async def load_authority(self, operation_id: str, approval_id: int, event_id: int) -> str:
        self._reach_database()
        return ""

    @activity.defn(name="begin_execution")
    async def begin_execution(self, operation_id: str, approval_id: int, event_id: int) -> str:
        return ""

    @activity.defn(name="run_action")
    async def run_action(self, operation_id: str) -> dict[str, Any]:
        self._reach_database()
        return {"wait": True}

    @activity.defn(name="begin_scan")
    async def begin_scan(self, operation_id: str) -> list[dict[str, Any]]:
        return []

    @activity.defn(name="close_scan")
    async def close_scan(self, operation_id: str, reason: str) -> str:
        self._reach_database()
        return "succeeded"

    @activity.defn(name="source_verify")
    async def source_verify(self, operation_id: str) -> dict[str, str]:
        return {"outcome": "failed", "reason": "no access"}

    @activity.defn(name="finish")
    async def finish(self, operation_id: str, outcome: str, reason: str) -> str:
        if self.broken:
            raise ApplicationError("no such operation", type=NON_RETRYABLE, non_retryable=True)
        self._reach_database()
        self.finished.append((outcome, reason))
        return "failed"


def run(fakes: Activities, kind: Any = operation.OperationWorkflow) -> str:
    async def go() -> str:
        client = await Client.connect(
            settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE
        )
        name = f"outage-{uuid.uuid4()}"
        async with Worker(
            client,
            task_queue=name,
            workflows=[kind],
            activities=[
                fakes.load_authority,
                fakes.begin_execution,
                fakes.run_action,
                fakes.begin_scan,
                fakes.close_scan,
                fakes.source_verify,
                fakes.finish,
            ],
            workflow_runner=UnsandboxedWorkflowRunner(),  # sees the made-small constants
        ):
            handle = await client.start_workflow(kind.run, "1", id=name, task_queue=name)
            if kind is operation.OperationWorkflow:  # the others need no approval
                await handle.signal(kind.approve, {"approval_id": 1, "event_id": 1})
            try:
                result = str(await asyncio.wait_for(handle.result(), BOUND))
            except TimeoutError:
                await handle.terminate()
                raise
            for event in (await handle.fetch_history()).events:
                if event.HasField("timer_started_event_attributes"):
                    gap = event.timer_started_event_attributes.start_to_fire_timeout.ToTimedelta()
                    fakes.longest = max(fakes.longest, gap)
            return result

    return asyncio.run(go())


def test_an_outage_of_four_minutes_during_the_wait_ends_as_failed() -> None:
    fakes = Activities(away=OUTAGE)
    assert run(fakes) == "failed"
    assert [outcome for outcome, _ in fakes.finished] == ["failed"]
    assert fakes.finished[0][1] and fakes.clock >= OUTAGE


@pytest.mark.parametrize(
    ("kind", "at"), [(HostDiscoveryWorkflow, "close_scan"), (SOURCE_VERIFY, "finish")]
)
def test_the_last_word_of_other_workflows_outlives_an_outage(kind: Any, at: str) -> None:
    fakes = Activities(away=OUTAGE, at=at)
    run(fakes, kind)
    assert len(fakes.finished) == 1 and fakes.clock >= OUTAGE


def test_an_error_that_cannot_heal_still_ends_the_last_word() -> None:
    with pytest.raises(WorkflowFailureError):
        run(Activities(away=OUTAGE, broken=True))


def test_a_wait_past_the_limit_ends_as_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operation, "FIRST_GAP", timedelta(milliseconds=50))
    monkeypatch.setattr(operation, "TURN_GAP", timedelta(milliseconds=200))
    monkeypatch.setattr(operation, "TURN_LIMIT", timedelta(seconds=2), raising=False)
    fakes = Activities()
    assert run(fakes) == "failed"
    assert fakes.finished == [("failed", "The server was busy with other jobs for five days.")]


def test_after_the_first_day_of_a_wait_the_question_comes_less_often(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the first day is over at once, so the second gap already is the slow one, however busy the PC
    for name, seconds in (("FIRST_GAP", 0.02), ("TURN_GAP", 0.02), ("SLOW_GAP", 0.04),
                          ("SLOW_AFTER", 0.0), ("TURN_LIMIT", 5.0)):  # fmt: skip
        monkeypatch.setattr(operation, name, timedelta(seconds=seconds), raising=False)
    fakes = Activities()
    assert run(fakes) == "failed"
    assert fakes.longest == operation.SLOW_GAP


def test_the_gaps_of_a_long_wait() -> None:
    assert operation.TURN_GAP == timedelta(minutes=2)
    assert operation.SLOW_GAP == timedelta(minutes=10)
    assert operation.SLOW_AFTER == timedelta(days=1)


def test_the_limit_of_a_wait_is_five_days() -> None:
    assert operation.TURN_LIMIT == timedelta(days=5)
