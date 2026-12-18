"""LeaseSweepWorkflow: what the Temporal Schedule starts every minute (decision 0026).

DETERMINISTIC CODE ONLY, like `operation.py`: the sweep itself is the `sweep_leases` activity.
"""

from datetime import timedelta

from temporalio import workflow

from workflows.operation import DB_RETRY

with workflow.unsafe.imports_passed_through():  # plain data, shared with the worker
    from fleet.operations.dispatch import schedule_id
    from fleet.schedules import LEASE_SWEEP

SCHEDULE_ID = schedule_id(LEASE_SWEEP.id)
INTERVAL = LEASE_SWEEP.every


@workflow.defn
class LeaseSweepWorkflow:
    @workflow.run
    async def run(self) -> int:
        """Expire the leases that ran out; returns how many."""
        count: int = await workflow.execute_activity(
            "sweep_leases", start_to_close_timeout=timedelta(seconds=60), retry_policy=DB_RETRY
        )
        return count
