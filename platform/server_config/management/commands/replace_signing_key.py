from typing import Any

from django.core.management.base import BaseCommand

from server_config import services


class Command(BaseCommand):
    help = (
        "Make a new key for signing orders to servers, in place of the old one (after somebody "
        "took over SHISO, or when the key of the vault was lost), and print its public half."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(
            f"New public key: {services.replace_key()}\n"
            "Now run `shiso-agent job allow` again, as root and with this key, on every server "
            "that has the old one. Until then that server refuses SHISO's orders and still accepts "
            "orders signed with the old key."
        )
