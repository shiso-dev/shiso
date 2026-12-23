from datetime import datetime
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from base.retention import require_privilege
from monitoring import partitions


class Command(BaseCommand):
    help = (
        "Make the next 3 days and 2 months of sample partitions, average each closed day to "
        "five-minute rows, and drop whole partitions past monitoring.raw_retention_days and "
        "monitoring.average_retention_days (decision 0170, point 10.2). Creating and dropping a "
        "partition needs SHISO_PRUNE_DB_PASSWORD (role shiso_prune), or the schema owner: "
        "scripts/monitoring_partitions.sh."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--now", default=None, help="ISO time to act at (tests move the clock)")
        parser.add_argument("--dry-run", action="store_true", help="only say what would be done")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            now = datetime.fromisoformat(options["now"]) if options["now"] else timezone.now()
        except ValueError:
            raise CommandError(
                "--now must be an ISO time, for example 2026-12-17T03:00:00+00:00."
            ) from None
        if now.tzinfo is None:
            raise CommandError("--now needs a time zone, for example +00:00.")
        if not options["dry_run"]:
            try:
                require_privilege("shiso_prune_drop_partition(text)", "EXECUTE")
            except CommandError as refused:
                raise CommandError(
                    f"{refused} Or run it as the schema owner: scripts/monitoring_partitions.sh."
                ) from None
        result = partitions.run(now, dry_run=options["dry_run"])
        for line in result.lines or ["nothing to do"]:
            self.stdout.write(line)
