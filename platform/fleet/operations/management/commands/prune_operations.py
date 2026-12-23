from collections import Counter

from base import retention
from base.configuration.values import settings_value
from fleet.operations.retention import prune_operations


class Command(retention.PruneCommand):
    help = (
        "Delete finished operations older than --days (default: setting "
        "fleet.operation_retention_days, 455; decision 0178) with their tasks, results, plan "
        "revisions, approvals and scan; keeps any scan the inventory still references. Runs as "
        "the schema owner: scripts/prune_operations.sh, or the scheduled job."
    )
    takes_days = True
    privileges = (("agents_agenttaskresult", "DELETE"),)
    script = "scripts/prune_operations.sh"

    def default_days(self) -> int:
        return int(settings_value("fleet.operation_retention_days"))

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> Counter[str]:
        return prune_operations(days, batch_size=batch_size, dry_run=dry_run)
