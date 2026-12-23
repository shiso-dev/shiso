from typing import Any

from django.core.management.base import BaseCommand

from monitoring.heartbeat import send_heartbeat


class Command(BaseCommand):
    help = "Send the SHISO heartbeat if it is switched on and everything is healthy (MR10)."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write("sent" if send_heartbeat() else "not sent")
