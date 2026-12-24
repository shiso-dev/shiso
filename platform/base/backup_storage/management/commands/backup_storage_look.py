from typing import Any

from django.core.management.base import BaseCommand

from base.backup_storage.services import look_again


class Command(BaseCommand):
    help = "Look whether each unchangeable backup destination still is. It only reads."

    def handle(self, *args: Any, **options: Any) -> None:
        seen, lost, silent = look_again()
        self.stdout.write(f"{seen} seen, {lost} no longer unchangeable, {silent} did not answer")
