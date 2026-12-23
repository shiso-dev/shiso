"""What discovery schedules (decision 0170): the re-scan, and the prunes of old scheduled scans and
settled drift proposals."""

from datetime import timedelta

from base.scheduling import ScheduledJob, prune

# Every minute: hosts are spread over the 15-minute slot (`rescan.py`).
RESCAN = ScheduledJob(
    id="shiso-discovery-rescan",
    every=timedelta(minutes=1),
    workflow="RescanWorkflow",
    enabled_by="SHISO_DISCOVERY_SCHEDULE",
)

SCHEDULES = [
    RESCAN,
    prune(
        "prune_rescans",  # decision 0059
        timedelta(days=1),
        as_owner=True,
        run="discovery.retention.prune_rescans",
        days="discovery.rescan_retention_days",
        needs=(
            ("agents_agenttaskresult", "DELETE"),
            ("operations_planrevision", "DELETE"),
            ("audit_auditevent", "DELETE"),
        ),
    ),
    prune(
        "prune_drift_proposals",  # decision 0178
        timedelta(days=1),
        run="discovery.retention.prune_drift_proposals",
        days="fleet.operation_retention_days",
        noun="drift proposals",
    ),
]
