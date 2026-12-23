from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from base.configuration.values import settings_value
from monitoring.retention_deliveries import prune_deliveries


class Command(BaseCommand):
    help = (
        "Delete alert deliveries created more than --days ago (default: setting "
        "monitoring.delivery_retention_days; decision 0170). Runs daily."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--days", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        days = options["days"] or int(settings_value("monitoring.delivery_retention_days"))
        if days < 1:
            raise CommandError("--days must be at least 1.")
        count = prune_deliveries(days, dry_run=options["dry_run"])
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} (older than {days} days): {count} deliveries")
