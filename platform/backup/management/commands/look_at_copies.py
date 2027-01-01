from typing import Any

from django.core.management.base import BaseCommand

from backup.looking import look_at_copies


class Command(BaseCommand):
    help = "Look for the copies that SHISO has not seen yet, and list the stores that are due."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"{look_at_copies()} copies looked at")
