"""HostDiscoveryWorkflow v1 (decision 0052): scan one host with four read-only agent tasks.

DETERMINISTIC CODE ONLY, like `operation.py`. There is no approval to wait for (the action is
read-only, decision 0041); every decision lives in an activity. The four tasks run one after the
other, each through the existing `run_agent_task` activity (one task per step, decision 0030). If a
task does not succeed, the scan is closed as failed with the reason; probes that merely report
`denied` or `unsupported` are part of a successful, partial scan.
"""

from typing import Any

from temporalio import workflow
from temporalio.exceptions import ActivityError

from workflows.operation import (
    ACTION_RETRY,
    ACTIVITY_TIMEOUT,
    AGENT_HEARTBEAT_TIMEOUT,
    AGENT_RETRY,
    AGENT_STEP_TIMEOUT,
    DB_RETRY,
    MAX_REASON,
)

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from base.runner.retries import FINISH_RETRY


@workflow.defn
class HostDiscoveryWorkflow:
    def __init__(self) -> None:
        self._phase = "starting"

    @workflow.query
    def phase(self) -> str:
        return self._phase

    async def _activity(self, name: str, *args: Any, retry: Any = DB_RETRY) -> Any:
        return await workflow.execute_activity(
            name, args=list(args), start_to_close_timeout=ACTIVITY_TIMEOUT, retry_policy=retry
        )

    @workflow.run
    async def run(self, operation_id: str) -> str:
        self._phase = "running"
        reason, outcome = "", "succeeded"
        try:
            steps = await self._activity("begin_scan", operation_id, retry=ACTION_RETRY)
            for step in steps:
                self._phase = f"waiting_for_{step['task_type']}"
                verdict = await workflow.execute_activity(
                    "run_agent_task",
                    args=[operation_id, step["step_id"], step["task_type"], step["args"],
                          step["resource"], step["host_id"]],
                    start_to_close_timeout=AGENT_STEP_TIMEOUT,
                    heartbeat_timeout=AGENT_HEARTBEAT_TIMEOUT,
                    retry_policy=AGENT_RETRY,
                )  # fmt: skip
                if verdict["outcome"] != "succeeded":
                    reason = f"{step['task_type']}: {verdict['reason']}"[:MAX_REASON]
                    outcome = verdict["outcome"]  # failed | needs_attention
                    break
        except ActivityError as exc:
            reason, outcome = str(exc.cause or exc)[:MAX_REASON], "unsure"
        # the scan's last word: without it the operation is never finished
        closed = await self._activity("close_scan", operation_id, reason, retry=FINISH_RETRY)
        if outcome == "succeeded" and closed != "succeeded":
            outcome, reason = "failed", "the scan could not be recorded"
        if outcome == "needs_attention":
            self._phase = "needs_attention"  # run_agent_task already moved the operation
            return "needs_attention"
        state = await self._activity("finish", operation_id, outcome, reason, retry=FINISH_RETRY)
        self._phase = state or outcome
        return str(self._phase)
