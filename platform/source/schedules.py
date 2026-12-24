"""What this module schedules. Plain data only: no Temporal here."""

from datetime import timedelta

from base.scheduling import ScheduledJob, prune

MINUTE = ScheduledJob(
    id="shiso-source-minute", every=timedelta(minutes=1), workflow="SourceMinuteWorkflow"
)

SCHEDULES = [
    MINUTE,
    prune(
        "source_prune_commits",
        timedelta(days=1),
        run="source.checking.prune_commits",
        noun="branches and commits",
    ),
]
