from typing import Any

from django.core.management.base import BaseCommand

from backup.stores import make_passwords


class Command(BaseCommand):
    help = "Make the passwords of new backup stores. It needs the recovery key."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"{make_passwords()} passwords of backup stores made")
