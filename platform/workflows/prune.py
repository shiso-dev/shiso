"""PruneWorkflow: what the Schedule of each job that runs a command starts (decision 0170, AR51).

DETERMINISTIC CODE ONLY, like `operation.py`: the work is the `run_prune` activity, which runs the
management command named in the schedule. One workflow for every such job of every module.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

from workflows.operation import NON_RETRYABLE

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from fleet.operations.dispatch import TASK_QUEUE as MAIN_QUEUE

# The task queue of the prune worker (`prune_worker.py`), the only worker that needs the
# password of `shiso_prune`: every `as_owner` job is started on it (`worker.build_schedule`).
# Derived from the main queue, so each installation has its own.
TASK_QUEUE = f"{MAIN_QUEUE}:prune"
COMMAND_ERROR = "CommandError"  # the command ran and failed: running it again would not help
PRUNE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    maximum_attempts=2,
    non_retryable_error_types=[NON_RETRYABLE, COMMAND_ERROR],
)


@workflow.defn
class PruneWorkflow:
    @workflow.run
    async def run(self, command: str, as_owner: bool) -> str:
        """Run `manage.py prune <command>`, or `manage.py <command>` for a job without a `run` of
        its own (`prune_activities.arguments`); returns its last line."""
        line: str = await workflow.execute_activity(
            "run_prune",
            args=[command, as_owner],
            start_to_close_timeout=timedelta(minutes=30),
            retry_policy=PRUNE_RETRY,
        )
        return line
