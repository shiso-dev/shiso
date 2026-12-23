from base import retention
from base.configuration.values import settings_value
from fleet.agents.retention import prune_task_outputs


class Command(retention.PruneCommand):
    help = (
        "Clear the output of agent task results older than --days (default "
        "setting fleet.task_output_retention_days, 90; decision 0170). The runtime role may not "
        "update them: scripts/prune_task_outputs.sh, or the scheduled job."
    )
    takes_days = True
    privileges = (("agents_agenttaskresult", "UPDATE"),)
    script = "scripts/prune_task_outputs.sh"
    noun = "task outputs"
    verbs = ("cleared", "would clear")

    def default_days(self) -> int:
        return int(settings_value("fleet.task_output_retention_days"))

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int:
        return prune_task_outputs(days, batch_size=batch_size, dry_run=dry_run)
