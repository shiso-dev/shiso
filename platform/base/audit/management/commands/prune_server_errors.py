from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from base.audit.retention import prune_server_errors
from base.configuration.values import settings_value
from base.retention import require_privilege


class Command(BaseCommand):
    help = (
        "Delete recorded server errors older than --days. The runtime role may not delete them "
        "(they are evidence), so run it as the schema owner: scripts/prune_server_errors.sh "
        "(decision 0132)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--days", type=int, default=None, help="default: setting base.error_retention_days"
        )
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["days"] is None:
            options["days"] = settings_value("base.error_retention_days")
        if options["days"] < 1:
            raise CommandError("--days must be at least 1.")
        if not options["dry_run"]:
            require_privilege("audit_servererror", "DELETE", "scripts/prune_server_errors.sh")
        count = prune_server_errors(options["days"], dry_run=options["dry_run"])
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} (older than {options['days']} days): {count} server errors")
