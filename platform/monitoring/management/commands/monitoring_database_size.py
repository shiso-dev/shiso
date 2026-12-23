from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from monitoring import database_size


class Command(BaseCommand):
    help = (
        "Store the database size as the newest platform sample and report the largest tables and "
        "any row in a default partition (decision 0170, point 10.5). Runs hourly."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        report = database_size.record(timezone.now())
        self.stdout.write(f"database {report['bytes']} bytes (limit {report['limit']})")
        self.stdout.write("largest tables: " + ", ".join(report["largest"]))
        if report["default_rows"]:
            self.stdout.write(f"{report['default_rows']} rows are in a default partition")
