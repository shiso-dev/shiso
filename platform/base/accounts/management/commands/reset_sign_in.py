from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError, CommandParser

from base.accounts import services
from base.accounts.models import User


class Command(BaseCommand):
    help = (
        "Reset a person's sign-in (for the last administrator, who cannot do it on screen) "
        "and print a single-use link to set a new password."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("username")

    def handle(self, *args: Any, **options: Any) -> None:
        person = User.objects.filter(username=options["username"]).first()
        if person is None:
            raise CommandError(f"No person named {options['username']}.")
        try:
            raw = services.reset_sign_in(services.system_actor(), person)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages)) from None
        self.stdout.write(f"{settings.SHISO_BASE_URL}/invite/{raw}")
