"""The workflows of this module. Deterministic code only: no Django, clock, network or randomness
here; the work is in activities (`source/jobs.py`), and `finish` is the one that closes every
operation (`workflows/activities.py`)."""

import contextlib
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    TimeoutError,
    TimeoutType,
    WorkflowAlreadyStartedError,
)

from base.runner.names import NON_RETRYABLE

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from base.runner.queues import BACKGROUND_QUEUE, schedule_id
    from base.runner.retries import FINISH_RETRY

RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=5,
    non_retryable_error_types=[NON_RETRYABLE],
)
# Two questions to the Git host, each of 60 seconds and 30 to end it, and looking up its name.
CHECK_TIMEOUT = timedelta(minutes=4)
FINISH_TIMEOUT = timedelta(seconds=60)
MAX_REASON = 200
FORGET_TIMEOUT = timedelta(minutes=4)  # below the five that a run of the schedule may take
ONCE = RetryPolicy(maximum_attempts=1)  # the next run is a minute away


SHORT = timedelta(seconds=60)
SILENCE = timedelta(minutes=1)  # the worker of a look died
# For a free slot of the background worker; then the repository is let go.
IN_LINE = timedelta(minutes=5)
# Looks at the same time: 500 repositories every two minutes, each of one to two seconds, and well
# below the slots of the background worker (32) and the processes of the Git service (512).
LANES = 8
LOOKS_IN_A_ROW = 200  # then the lane ends, and the next minute starts another
WAITS, WAIT = 60, timedelta(seconds=2)  # of "Fetch now" for a look that runs already
NO_WORKER = "No worker was free to fetch it. Try again in a few minutes."
STILL_LOOKING = (
    "SHISO is already fetching this repository, which takes long. Its commits show when it is done."
)


@workflow.defn
class SourceMinuteWorkflow:
    """What the schedule starts every minute. A run that still goes on when the next is due makes
    Temporal skip that one, so this one waits for no look."""

    @workflow.run
    async def run(self) -> None:
        due: int = await workflow.execute_activity(
            "source_due", start_to_close_timeout=SHORT, retry_policy=ONCE
        )
        for lane in range(min(due, LANES)):
            with contextlib.suppress(WorkflowAlreadyStartedError):  # it has not come to its end
                await workflow.start_child_workflow(
                    SourceLaneWorkflow.run,
                    id=schedule_id(f"shiso-source-lane-{lane}"),
                    task_queue=BACKGROUND_QUEUE,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                )
        await workflow.execute_activity(
            "source_forget", start_to_close_timeout=FORGET_TIMEOUT, retry_policy=ONCE
        )


@workflow.defn
class SourceLaneWorkflow:
    """Looks at one repository after the other until none is due. A slow one holds up its lane."""

    @workflow.run
    async def run(self) -> None:
        for _ in range(LOOKS_IN_A_ROW):
            claim: dict[str, int] | None = await workflow.execute_activity(
                "source_claim", start_to_close_timeout=SHORT, retry_policy=ONCE
            )
            if claim is None:
                return
            with contextlib.suppress(ActivityError):
                await _look(claim)


async def _look(claim: dict[str, int]) -> str | None:
    """One look at a claimed repository. When it ends without a word, the repository is let go. It
    may take long, so also for "Fetch now" it holds no slot of what else people start."""
    try:
        state: str | None = await workflow.execute_activity(
            "source_look",
            claim["repository"],
            task_queue=BACKGROUND_QUEUE,
            schedule_to_start_timeout=IN_LINE,
            start_to_close_timeout=timedelta(seconds=claim["seconds"]),
            heartbeat_timeout=SILENCE,
            retry_policy=ONCE,
        )
        return state
    except ActivityError:
        await workflow.execute_activity(
            "source_let_go",
            claim["repository"],
            start_to_close_timeout=SHORT,
            retry_policy=RETRY,
        )
        raise


@workflow.defn
class SourceFetchWorkflow:
    """What "Fetch now" does: the same look as the schedule's, for one repository and at once."""

    @workflow.run
    async def run(self, operation_id: str) -> str:
        try:
            outcome, reason = await self._fetch(operation_id)
        except ActivityError as exc:
            outcome, reason = "failed", _why(exc)
        return await _finish(operation_id, outcome, reason)

    async def _fetch(self, operation_id: str) -> tuple[str, str]:
        for _ in range(WAITS):
            claim: dict[str, int] = await workflow.execute_activity(
                "source_fetch_claim", operation_id, start_to_close_timeout=SHORT, retry_policy=ONCE
            )
            if claim:
                break
            await workflow.sleep(WAIT)
        else:
            return "failed", STILL_LOOKING
        done: dict[str, str] = await workflow.execute_activity(
            "source_fetched",
            args=[operation_id, await _look(claim)],
            start_to_close_timeout=SHORT,
            retry_policy=RETRY,
        )
        return done["outcome"], done["reason"]


def _why(error: ActivityError) -> str:
    cause = error.cause
    if isinstance(cause, TimeoutError) and cause.type == TimeoutType.SCHEDULE_TO_START:
        return NO_WORKER
    return str(cause or error)[:MAX_REASON]


async def _finish(operation_id: str, outcome: str, reason: str) -> str:
    await workflow.execute_activity(
        "finish",
        args=[operation_id, outcome, reason],
        start_to_close_timeout=FINISH_TIMEOUT,
        retry_policy=FINISH_RETRY,
    )
    return outcome


@workflow.defn
class SourceVerifyWorkflow:
    @workflow.run
    async def run(self, operation_id: str) -> str:
        try:
            done: dict[str, Any] = await workflow.execute_activity(
                "source_verify",
                operation_id,
                start_to_close_timeout=CHECK_TIMEOUT,
                retry_policy=RETRY,
            )
            outcome, reason = done["outcome"], done["reason"]
        except ActivityError as exc:
            outcome, reason = "failed", str(exc.cause or exc)[:MAX_REASON]
        return await _finish(operation_id, outcome, reason)
