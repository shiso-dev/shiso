"""RescanWorkflow: what the every-minute Temporal Schedule starts (decisions 0045, 0058, 0124).

DETERMINISTIC CODE ONLY, like `operation.py`: the work is the `start_rescans` activity, which
creates one `host.discover` operation per due host that has adopted resources; each host is
still scanned once per 15-minute slot (`discovery/rescan.py`).
"""

from datetime import timedelta

from temporalio import workflow

from workflows.operation import DB_RETRY

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from discovery.schedules import RESCAN
    from fleet.operations.dispatch import schedule_id

SCHEDULE_ID = schedule_id(RESCAN.id)
INTERVAL = RESCAN.every


@workflow.defn
class RescanWorkflow:
    @workflow.run
    async def run(self) -> int:
        """Start the re-scans; returns how many."""
        count: int = await workflow.execute_activity(
            "start_rescans", start_to_close_timeout=timedelta(seconds=60), retry_policy=DB_RETRY
        )
        return count
