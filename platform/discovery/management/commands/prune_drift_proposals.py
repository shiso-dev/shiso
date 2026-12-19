from base import retention
from base.configuration.values import settings_value
from discovery.retention import prune_drift_proposals


class Command(retention.PruneCommand):
    help = (
        "Delete drift proposals accepted or rejected more than --days ago (default: setting "
        "fleet.operation_retention_days; decision 0178). An open proposal is never deleted. "
        "Runs as the runtime role."
    )
    takes_days = True
    noun = "drift proposals"

    def default_days(self) -> int:
        return int(settings_value("fleet.operation_retention_days"))

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int:
        return prune_drift_proposals(days, batch_size=batch_size, dry_run=dry_run)
