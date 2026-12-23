from typing import Any

from django.core.management.base import BaseCommand

from monitoring.delivery import send_due


class Command(BaseCommand):
    help = "Send the alert deliveries that are due (every minute; decision 0170 point 5)."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"tried: {send_due()} deliveries")
