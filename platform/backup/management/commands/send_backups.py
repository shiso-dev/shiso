from typing import Any

from django.core.management.base import BaseCommand

from backup.send import send_copies


class Command(BaseCommand):
    help = "Start sending the finished backups that wait for a destination."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"{send_copies()} copies started")
