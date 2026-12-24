from typing import Any

from django.core.management.base import BaseCommand

from server_config import services


class Command(BaseCommand):
    help = (
        "Make a new key for signing orders to servers, in place of the old one (after somebody "
        "took over SHISO, or when the key of the vault was lost), and print its public half."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        public = services.replace_key()
        self.stdout.write(
            f"New public key: {public}\n"
            "Now run this command once on every server that has the old key. Until then that "
            "server refuses SHISO's orders and still accepts orders signed with the old key.\n"
            f"sudo shiso-agent job allow server --approval-key {public}"
        )
