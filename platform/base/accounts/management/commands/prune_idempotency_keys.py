from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from base.accounts import idempotency


class Command(BaseCommand):
    help = (
        "Delete Idempotency-Key records older than 24 hours (decision 0133). "
        "Runs as the runtime role: the table is ordinary DML."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        count = idempotency.prune(dry_run=options["dry_run"])
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} idempotency records: {count}")
