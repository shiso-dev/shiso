from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from base.audit.retention import prune_audit_events
from base.configuration.values import settings_value
from base.retention import require_privilege


class Command(BaseCommand):
    help = (
        "Delete audit events older than --days (default: setting base.audit_retention_days, "
        "one year; "
        "decision 0170). The runtime role may not delete them, so it runs as the schema owner, "
        "from the scheduled job (needs SHISO_MIGRATE_DB_PASSWORD in the worker)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--days", type=int, default=None, help="default: setting base.audit_retention_days"
        )
        parser.add_argument("--batch-size", type=int, default=5000)
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["days"] is None:
            options["days"] = settings_value("base.audit_retention_days")
        if options["days"] < 1 or options["batch_size"] < 1:
            raise CommandError("--days and --batch-size must be at least 1.")
        if not options["dry_run"]:
            require_privilege("audit_auditevent", "DELETE", "scripts/prune_audit_events.sh")
        count = prune_audit_events(
            options["days"], batch_size=options["batch_size"], dry_run=options["dry_run"]
        )
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} (older than {options['days']} days): {count} audit events")
