"""What discovery schedules (decision 0170): the re-scan, and the prune of old scheduled scans."""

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
    prune("prune_rescans", timedelta(days=1), as_owner=True),  # decision 0059
]
