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
    prune(
        "prune_agent_nonces",  # agent-v1.md section 4.4
        timedelta(minutes=5),
        run="fleet.agents.nonces.prune_nonces",
        noun="expired agent nonces",
    ),
    prune(
        "prune_operations",  # decision 0170, 1 year
        timedelta(days=1),
        as_owner=True,
        run="fleet.operations.retention.prune_operations",
        days="fleet.operation_retention_days",
        needs=(("agents_agenttaskresult", "DELETE"), ("operations_planrevision", "DELETE")),
    ),
    prune(
        "prune_task_outputs",  # decision 0170, 90 days
        timedelta(days=1),
        as_owner=True,
        run="fleet.agents.retention.prune_task_outputs",
        days="fleet.task_output_retention_days",
        noun="task outputs",
        verbs=("cleared", "would clear"),
        needs=(("shiso_prune_task_outputs(bigint[])", "EXECUTE"),),
    ),
]
