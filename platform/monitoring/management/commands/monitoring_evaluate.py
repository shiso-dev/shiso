from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from monitoring import evaluator


class Command(BaseCommand):
    help = "Judge the newest complete minutes against the alert rules, once. Runs every 60 s."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"evaluated {evaluator.evaluate(timezone.now())} subjects")
