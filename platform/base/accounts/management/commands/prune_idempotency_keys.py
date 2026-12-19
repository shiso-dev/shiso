from base import retention
from base.accounts import idempotency


class Command(retention.PruneCommand):
    help = (
        "Delete Idempotency-Key records older than 24 hours (decision 0133). "
        "Runs as the runtime role: the table is ordinary DML."
    )
    noun = "idempotency records"

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int:
        return idempotency.prune(batch_size=batch_size, dry_run=dry_run)
