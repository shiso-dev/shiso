from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from base.configuration.values import settings_value
from base.retention import require_privilege
from fleet.operations.retention import prune_operations


class Command(BaseCommand):
    help = (
        "Delete finished operations older than --days (default: setting "
        "fleet.operation_retention_days, "
        "one year; decision 0170) with their tasks, results, plan revisions, approvals and scan; "
        "keeps any scan the inventory still references. Runs as the schema owner: "
        "scripts/prune_operations.sh, or the scheduled job."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--days", type=int, default=None, help="default: setting fleet.operation_retention_days"
        )
        parser.add_argument("--batch-size", type=int, default=500)
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["days"] is None:
            options["days"] = settings_value("fleet.operation_retention_days")
        if options["days"] < 1 or options["batch_size"] < 1:
            raise CommandError("--days and --batch-size must be at least 1.")
        if not options["dry_run"]:
            require_privilege("agents_agenttaskresult", "DELETE", "scripts/prune_operations.sh")
        counts = prune_operations(
            options["days"], batch_size=options["batch_size"], dry_run=options["dry_run"]
        )
        verb = "would delete" if options["dry_run"] else "deleted"
        detail = ", ".join(f"{n} {name}" for name, n in sorted(counts.items())) or "nothing"
        self.stdout.write(f"{verb} (older than {options['days']} days): {detail}")
