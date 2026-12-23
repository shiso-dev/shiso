from base import retention
from base.audit.retention import prune_server_errors
from base.configuration.values import settings_value


class Command(retention.PruneCommand):
    help = (
        "Delete recorded server errors older than --days. The runtime role may not delete them "
        "(they are evidence), so run it as the schema owner: scripts/prune_server_errors.sh "
        "(decision 0132)."
    )
    takes_days = True
    privileges = (("audit_servererror", "DELETE"),)
    script = "scripts/prune_server_errors.sh"
    noun = "server errors"

    def default_days(self) -> int:
        return int(settings_value("base.error_retention_days"))

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int:
        return prune_server_errors(days, batch_size=batch_size, dry_run=dry_run)
