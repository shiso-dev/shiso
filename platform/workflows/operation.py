"""OperationWorkflow v1: wait durably for an approval, re-check it in Django, run, record.

DETERMINISTIC CODE ONLY. No Django, ORM, network, clock, randomness or environment access here:
everything that touches the outside world is an activity (`workflows.activities`), called by name
so this module imports only temporalio, the standard library and the plain parts of `base.runner`.
`workflows/tests/test_workflow_replay.py` enforces the import/call rules and replays saved
histories.

The approval signal carries IDs only and is never trusted: `load_authority` reloads the approval
from the database. A signal that fails the check is audited in the activity and the workflow keeps
waiting, so a forged signal changes nothing.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

from base.runner.names import NON_RETRYABLE

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from base.runner.retries import FINISH_RETRY

# Database activities: a few quick retries for a transient outage; then the workflow fails loudly.
DB_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=5,
    non_retryable_error_types=[NON_RETRYABLE],
)
# run_action writes its result once, so repeating it after a lost acknowledgment is safe.
ACTION_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=10,
    non_retryable_error_types=[NON_RETRYABLE],
)
# An agent step waits for a host, so it has its own limits: it runs well past ACTIVITY_TIMEOUT,
# heartbeats while it polls, and a retry (after a lost worker) finds the task it made.
AGENT_STEP_TIMEOUT = timedelta(minutes=45)
AGENT_HEARTBEAT_TIMEOUT = timedelta(seconds=30)
AGENT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=60),
    maximum_attempts=6,
    non_retryable_error_types=[NON_RETRYABLE],
)
ACTIVITY_TIMEOUT = timedelta(seconds=60)
# A job that runs for hours is asked about soon after its start or a cancel, then less and less
# often, up to the gap that its action names. Nothing waits in between but a timer.
FIRST_GAP = timedelta(seconds=10)
# While another job has its turn on the server, the question for ours comes less and less often too.
<<<<<<< refs/heads/bk2c
# shortcut: a question is about eleven entries in the history, which ends at 51,200, so this is good
# for about six days of waiting; who asks first when the turn is free gets it.
TURN_GAP = timedelta(minutes=2)
=======
# shortcut: who asks first when the turn is free gets it.
TURN_GAP = timedelta(minutes=2)
# A question is about eleven entries in the history, which ends at 51,200: good for six days.
TURN_LIMIT = timedelta(days=5)
NO_TURN = "The server was busy with other jobs for five days."
>>>>>>> refs/remotes/public/development
# Past the job's longest time SHISO goes on asking this long: it may have been off, and an agent
# takes up to a minute to come back, perhaps with an end that has been known for hours.
LAST_WORDS = timedelta(minutes=3)
MAX_REASON = 200
MAX_ID = 2**63


def _id(value: Any) -> int:
    """A forged payload must not break signal decoding or reach the database as a bad number."""
    return value if type(value) is int and 0 < value < MAX_ID else 0


class _AgentStepFailed(Exception):
    """A clean failure: the agent reported one, or the turn on the server never came."""


@dataclass
class _Approval:
    approval_id: int
    event_id: int


@workflow.defn
class OperationWorkflow:
    def __init__(self) -> None:
        self._inbox: list[_Approval] = []
        self._seen_events: set[int] = set()
        self._phase = "waiting"
        self._cancel_hint = False

    @workflow.signal
    def approve(self, message: Any) -> None:
        """{operation_id, approval_id, event_id}; only the IDs are used, and only as a hint."""
        fields = message if isinstance(message, dict) else {}
        approval = _Approval(_id(fields.get("approval_id")), _id(fields.get("event_id")))
        if approval.event_id:
            if approval.event_id in self._seen_events:
                return  # the dispatcher delivered this event twice
            self._seen_events.add(approval.event_id)
        self._inbox.append(approval)

    @workflow.signal
    def cancel_operation(self, message: Any) -> None:
        """A hint only: `confirm_canceled` asks the database before the workflow ends."""
        self._cancel_hint = True

    @workflow.query
    def phase(self) -> str:
        return self._phase

    async def _activity(self, name: str, *args: Any, retry: RetryPolicy = DB_RETRY) -> Any:
        return await workflow.execute_activity(
            name, args=list(args), start_to_close_timeout=ACTIVITY_TIMEOUT, retry_policy=retry
        )

    async def _finish(self, operation_id: str, outcome: str, reason: str) -> Any:
        return await self._activity("finish", operation_id, outcome, reason, retry=FINISH_RETRY)

    async def _cancel_confirmed(self, operation_id: str) -> bool:
        self._cancel_hint = False
        if await self._activity("confirm_canceled", operation_id):
            self._phase = "canceled"
            return True
        return False  # forged or stale: the database says it is not canceled

    async def _execute(self, operation_id: str, ids: tuple[Any, ...]) -> str | None:
        """Run the approved operation; its final state, or None if the approval lapsed."""
        step: Any = None
        try:
            if await self._activity("begin_execution", *ids):
                return None  # the approval lapsed in between; rejected and audited there
            self._phase = "running"
            # None for an action the worker does itself; a step dict for an agent action, or
            # {"steps": [...]} for several: one after the other, up to the first that does not
            # succeed. The recorded result picks the branch, so old histories replay.
            step = await self._first_step(operation_id)
            for one in step.get("steps", [step]) if step else []:
                self._phase = "waiting_for_agent"
                verdict = await self._agent_step(operation_id, one)
                if verdict["outcome"] == "succeeded" and "watch" in one:
                    verdict = await self._watch(operation_id, one)
                if verdict["outcome"] == "needs_attention":
                    self._phase = "needs_attention"  # the activity already moved the operation
                    return "needs_attention"
                if verdict["outcome"] == "canceled":
                    await self._finish(operation_id, "canceled", "")
                    self._phase = "canceled"
                    return "canceled"
                if verdict["outcome"] == "failed":
                    raise _AgentStepFailed(verdict["reason"])
        except _AgentStepFailed as exc:
            await self._finish(operation_id, "failed", str(exc)[:MAX_REASON])
            self._phase = "failed"
            return "failed"
        except ActivityError as exc:
            reason = str(exc.cause or exc)[:MAX_REASON]
            # A broken agent step may have reached the host: `unsure` lets finish decide.
            outcome = "unsure" if step else "failed"
            state = await self._finish(operation_id, outcome, reason)
            self._phase = state or "failed"
            return self._phase
        await self._finish(operation_id, "succeeded", "")
        self._phase = "succeeded"
        return "succeeded"

    async def _first_step(self, operation_id: str) -> Any:
        """What `run_action` answers, once it is this operation's turn on its server. Nothing is
        held meanwhile. A cancel wakes this up: the activity then answers with the steps, and the
        first of them is not started. No history from before has a "wait"."""
<<<<<<< refs/heads/bk2c
        gap = FIRST_GAP
=======
        gap, give_up = FIRST_GAP, workflow.now() + TURN_LIMIT
>>>>>>> refs/remotes/public/development
        while True:
            step = await self._activity("run_action", operation_id, retry=ACTION_RETRY)
            if not step or "wait" not in step:
                return step
<<<<<<< refs/heads/bk2c
=======
            if workflow.now() >= give_up:
                raise _AgentStepFailed(NO_TURN)
>>>>>>> refs/remotes/public/development
            try:
                await workflow.wait_condition(lambda: self._cancel_hint, timeout=gap)
                self._cancel_hint = False
            except TimeoutError:
                gap = min(2 * gap, TURN_GAP)

    @workflow.run
    async def run(self, operation_id: str) -> str:
        while True:
            self._phase = "waiting"
            await workflow.wait_condition(lambda: bool(self._inbox) or self._cancel_hint)
            if self._cancel_hint:
                if await self._cancel_confirmed(operation_id):
                    return "canceled"
                continue
            approval = self._inbox.pop(0)
            self._phase = "authorizing"
            ids = (operation_id, approval.approval_id, approval.event_id)
            if await self._activity("load_authority", *ids):
                continue  # rejected and audited there; keep waiting for a real approval
            if (final := await self._execute(operation_id, ids)) is not None:
                return final

    async def _agent_step(self, operation_id: str, step: dict[str, Any]) -> dict[str, str]:
        """The activity polls the database for the agent's result and heartbeats while it waits."""
        result: dict[str, str] = await workflow.execute_activity(
            "run_agent_task",
            args=[operation_id, step["step_id"], step["task_type"], step["args"], step["resource"],
                  step["host_id"]],
            start_to_close_timeout=AGENT_STEP_TIMEOUT,
            heartbeat_timeout=AGENT_HEARTBEAT_TIMEOUT,
            retry_policy=AGENT_RETRY,
        )  # fmt: skip
        return result

    async def _watch(self, operation_id: str, step: dict[str, Any]) -> dict[str, str]:
        """Until the job's end is known, or its longest time and `LAST_WORDS` are over.
        A cancel only wakes this up; the activity asks the database whether somebody wants the job
        to stop."""
        largest = timedelta(seconds=step["watch"]["gap_seconds"])
        deadline = workflow.now() + timedelta(seconds=step["watch"]["longest_seconds"])
        gap = min(FIRST_GAP, largest)
        overdue = False
        while True:
            try:
                await workflow.wait_condition(
                    lambda: self._cancel_hint, timeout=min(gap, deadline - workflow.now())
                )
                self._cancel_hint, gap = False, min(FIRST_GAP, largest)
            except TimeoutError:
                gap = min(2 * gap, largest)
            last = overdue and workflow.now() >= deadline
            if not overdue and workflow.now() >= deadline:
                overdue, gap = True, min(FIRST_GAP, largest)
                deadline = workflow.now() + min(
                    LAST_WORDS, timedelta(seconds=step["watch"]["longest_seconds"])
                )
            try:
                verdict: dict[str, str] = await workflow.execute_activity(
                    "watch_job",
                    args=[operation_id, step["step_id"], last],
                    start_to_close_timeout=ACTIVITY_TIMEOUT,
                    heartbeat_timeout=AGENT_HEARTBEAT_TIMEOUT,
                    retry_policy=AGENT_RETRY,
                )
            except ActivityError as exc:
                broken = isinstance(exc.cause, ApplicationError) and exc.cause.non_retryable
                if last or broken:
                    raise
                continue  # the database was away for minutes: the job runs on, ask again
            if verdict["outcome"] != "running":
                return verdict
