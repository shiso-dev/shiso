from collections import Counter

from base import retention
from base.configuration.values import settings_value
from discovery.retention import prune_rescans


class Command(retention.PruneCommand):
    help = (
        "Delete finished scheduled re-scans (idempotency key 'rescan:') older than --days, with "
        "their tasks, results, plan revisions, scan and audit rows; keeps any scan the inventory "
        "still references. Needs DELETE on the append-only tables, so run it as the schema owner: "
        "scripts/prune_rescans.sh (decision 0059)."
    )
    takes_days = True
    privileges = (("agents_agenttaskresult", "DELETE"), ("audit_auditevent", "DELETE"))
    script = "scripts/prune_rescans.sh"

    def default_days(self) -> int:
        return int(settings_value("discovery.rescan_retention_days"))

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> Counter[str]:
        return prune_rescans(days, batch_size=batch_size, dry_run=dry_run)
