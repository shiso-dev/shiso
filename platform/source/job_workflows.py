"""The workflow of "Verify". Deterministic code only: no Django, clock, network or randomness here;
the check is an activity (`source/jobs.py`), and `finish` is the one that closes every operation
(`workflows/activities.py`)."""

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

from base.runner.names import NON_RETRYABLE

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
        await workflow.execute_activity(
            "finish",
            args=[operation_id, outcome, reason],
            start_to_close_timeout=FINISH_TIMEOUT,
            retry_policy=RETRY,
        )
        return str(outcome)
