from base import retention
from base.audit.retention import prune_audit_events
from base.configuration.values import settings_value


class Command(retention.PruneCommand):
    help = (
        "Delete audit events older than --days (default: setting base.audit_retention_days, "
        "455), and the routine ones of the system actor older than "
        "base.system_audit_retention_days (decisions 0170, 0176, 0178). The runtime role may not "
        "delete them, so it runs as the schema owner, from the scheduled job (needs "
        "SHISO_MIGRATE_DB_PASSWORD in the worker)."
    )
    takes_days = True
    privileges = (("audit_auditevent", "DELETE"),)
    script = "scripts/prune_audit_events.sh"
    noun = "audit events"

    def default_days(self) -> int:
        return int(settings_value("base.audit_retention_days"))

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int:
        system_days = int(settings_value("base.system_audit_retention_days"))
        return prune_audit_events(days, system_days, batch_size=batch_size, dry_run=dry_run)
