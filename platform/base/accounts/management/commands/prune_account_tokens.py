from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from base.accounts.retention import prune_account_tokens
from base.configuration.values import settings_value


class Command(BaseCommand):
    help = (
        "Delete one-time account tokens (invitations, resets) used or expired more than --days ago "
        "(default: setting "
        "base.token_retention_days; decision 0170). Runs as the runtime role."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--days", type=int, default=None, help="default: setting base.token_retention_days"
        )
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["days"] is None:
            options["days"] = settings_value("base.token_retention_days")
        if options["days"] < 1:
            raise CommandError("--days must be at least 1.")
        count = prune_account_tokens(options["days"], dry_run=options["dry_run"])
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} (older than {options['days']} days): {count} account_tokens")
