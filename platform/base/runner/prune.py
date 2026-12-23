"""PruneWorkflow: what the Schedule of each job that runs a command starts (decision 0170, AR51).

DETERMINISTIC CODE ONLY (no Django, clock, network or environment): the work is the `run_prune`
activity, which runs the management command named in the schedule. One workflow for every such job
of every module.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

from base.runner.names import NON_RETRYABLE

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from base.runner.queues import PRUNE_QUEUE

TASK_QUEUE = PRUNE_QUEUE
COMMAND_ERROR = "CommandError"  # the command ran and failed: running it again would not help
PRUNE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    maximum_attempts=2,
    non_retryable_error_types=[NON_RETRYABLE, COMMAND_ERROR],
)


@workflow.defn
class PruneWorkflow:
    @workflow.run
    async def run(self, command: str, special: bool) -> str:
        """Run `manage.py prune <command>`, or `manage.py <command>` for a job without a `run`
        of its own; returns its last line. `special`: its role is not `runtime`
        (open runs carry this argument; the worker goes by the job's declaration)."""
        line: str = await workflow.execute_activity(
            "run_prune",
            args=[command, special],
            start_to_close_timeout=timedelta(minutes=30),
            retry_policy=PRUNE_RETRY,
        )
        return line
