from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from base.configuration.values import settings_value
from base.retention import require_privilege
from fleet.agents.retention import prune_task_outputs


class Command(BaseCommand):
    help = (
        "Clear the output of agent task results older than --days (default "
        "setting fleet.task_output_retention_days, 90; decision 0170). The runtime role may not "
        "update "
        "them: scripts/prune_task_outputs.sh, or the scheduled job."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="default: setting fleet.task_output_retention_days",
        )
        parser.add_argument("--batch-size", type=int, default=1000)
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["days"] is None:
            options["days"] = settings_value("fleet.task_output_retention_days")
        if options["days"] < 1 or options["batch_size"] < 1:
            raise CommandError("--days and --batch-size must be at least 1.")
        if not options["dry_run"]:
            require_privilege("agents_agenttaskresult", "UPDATE", "scripts/prune_task_outputs.sh")
        count = prune_task_outputs(
            options["days"], batch_size=options["batch_size"], dry_run=options["dry_run"]
        )
        verb = "would clear" if options["dry_run"] else "cleared"
        self.stdout.write(f"{verb} (older than {options['days']} days): {count} task outputs")
