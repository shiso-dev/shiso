from base import retention
from base.accounts.retention import prune_sessions


class Command(retention.PruneCommand):
    help = "Delete expired sign-in sessions (decision 0170). Runs as the runtime role."
    noun = "expired sessions"

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int:
        return prune_sessions(batch_size=batch_size, dry_run=dry_run)
