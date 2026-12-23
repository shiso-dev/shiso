from collections import Counter

from base import retention
from base.accounts.retention import prune_expired_rows
from base.configuration.values import settings_value


class Command(retention.PruneCommand):
    help = (
        "Delete every token, link and trusted browser --days after it stopped being usable: "
        "expired, used or revoked (default: setting base.token_retention_days; decision 0178). "
        "Runs as the runtime role."
    )
    takes_days = True

    def default_days(self) -> int:
        return int(settings_value("base.token_retention_days"))

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> Counter[str]:
        return prune_expired_rows(days, batch_size=batch_size, dry_run=dry_run)
