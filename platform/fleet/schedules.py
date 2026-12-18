"""What fleet schedules (decision 0170): the lease sweep, and the prunes of nonces, finished
operations, task outputs and what an agent sent."""

from datetime import timedelta

from base.scheduling import ScheduledJob, prune

LEASE_SWEEP = ScheduledJob(  # decision 0026
    id="shiso-lease-sweep",
    every=timedelta(minutes=1),
    workflow="LeaseSweepWorkflow",
    enabled_by="SHISO_LEASE_SWEEP_SCHEDULE",
)

SCHEDULES = [
    LEASE_SWEEP,
    prune("prune_agent_nonces", timedelta(minutes=5)),  # agent-v1.md section 4.4
    prune("prune_operations", timedelta(days=1), as_owner=True),  # decision 0170, 1 year
    prune("prune_task_outputs", timedelta(days=1), as_owner=True),  # decision 0170, 90 days
]
