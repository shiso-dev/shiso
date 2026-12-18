from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from base.accounts.retention import prune_trusted_browsers


class Command(BaseCommand):
    help = "Delete trusted browsers past their expiry (decision 0138). Runs as the runtime role."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        count = prune_trusted_browsers(dry_run=options["dry_run"])
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} expired trusted browsers: {count}")
