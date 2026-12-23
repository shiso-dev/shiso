"""The scheduled work base brings to the main worker (`base/runner/worker.py`): the one workflow
that runs a management command, for the jobs in every module's `schedules.py`."""

from base.runner.prune import PruneWorkflow
from base.runner.prune_activities import run_plain_prune

WORKFLOWS = [PruneWorkflow]
ACTIVITIES = [run_plain_prune]
