from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from fleet.agents.nonces import prune_nonces


class Command(BaseCommand):
    help = (
        "Delete agent request nonces past their retention time (agent-v1.md section 4.4). Run it "
        "every few minutes: scripts/prune_agent_nonces.sh."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        count = prune_nonces(dry_run=options["dry_run"])
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} expired agent nonces: {count}")
