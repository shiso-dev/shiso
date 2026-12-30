"""Every minute: send the queued emails that are due (`base.mail_server.queue`)."""

from typing import Any

from django.core.management.base import BaseCommand

from base.mail_server.queue import send_due


class Command(BaseCommand):
    help = "Send the queued emails that are due."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"tried: {send_due()} emails")
