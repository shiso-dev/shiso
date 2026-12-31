"""DeployCheckWorkflow v1: ask the server, then its Odoo's facts page by page, then make the plan.

DETERMINISTIC CODE ONLY, like `workflows/operation.py`. There is no approval to wait for: a check
changes nothing. Which question comes next is decided in an activity, from the answers stored.
"""

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from base.runner.retries import FINISH_RETRY

from workflows.operation import (
    ACTION_RETRY,
    ACTIVITY_TIMEOUT,
    AGENT_HEARTBEAT_TIMEOUT,
    AGENT_RETRY,
    AGENT_STEP_TIMEOUT,
    MAX_REASON,
)

# Comparing the code and numbering it take up to 300 s each (`source.compare`).
CLOSE_TIMEOUT = timedelta(minutes=20)


@workflow.defn
class DeployCheckWorkflow:
    def __init__(self) -> None:
        self._phase = "starting"

    @workflow.query
    def phase(self) -> str:
        return self._phase

    async def _activity(self, name: str, *args: Any, limit: timedelta = ACTIVITY_TIMEOUT) -> Any:
        return await workflow.execute_activity(
            name, args=list(args), start_to_close_timeout=limit, retry_policy=ACTION_RETRY
        )

    @workflow.run
    async def run(self, operation_id: str) -> str:
        self._phase = "running"
        try:
            step = await self._activity("deploy_begin_check", operation_id)
            decided: dict[str, Any] = {}
            while step:
                self._phase = f"waiting_for_{step['task_type']}"
                await workflow.execute_activity(
                    "run_agent_task",
                    args=[operation_id, step["step_id"], step["task_type"], step["args"],
                          step["resource"], step["host_id"]],
                    start_to_close_timeout=AGENT_STEP_TIMEOUT,
                    heartbeat_timeout=AGENT_HEARTBEAT_TIMEOUT,
                    retry_policy=AGENT_RETRY,
                )  # fmt: skip
                decided = await self._activity("deploy_next_step", operation_id)
                step = decided.get("step")
            # also after a failure: it writes on the deployment why
            reason = await self._activity("deploy_close_check", operation_id, limit=CLOSE_TIMEOUT)
            reason = str(decided.get("failed") or reason)[:MAX_REASON]
        except ActivityError as exc:
            reason = str(exc.cause or exc)[:MAX_REASON]
        outcome = "failed" if reason else "succeeded"
        await workflow.execute_activity(
            "finish",
            args=[operation_id, outcome, reason],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=FINISH_RETRY,
        )
        self._phase = outcome
        return outcome
