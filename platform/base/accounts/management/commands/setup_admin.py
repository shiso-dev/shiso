from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection, transaction
from django.utils import timezone

from base.accounts.models import ADMINISTRATOR, AccountToken, Grant, Role, User
from base.accounts.services import administrator_exists, issue_token, log_history
from base.audit import services as audit
from base.tracking import track

_LOCK_KEY = 0x5348495F4F01  # serialises concurrent runs


class Command(BaseCommand):
    help = "Create the first administrator (inactive) and print a single-use setup link."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--username", required=True)
        parser.add_argument("--email", required=True)

    def handle(self, *args: Any, **options: Any) -> None:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK_KEY])
            if (
                User.objects.filter(is_superuser=True, is_active=True).exists()
                or administrator_exists()
            ):
                raise CommandError("An administrator already exists; nothing was changed.")
            setup_tokens = AccountToken.objects.filter(purpose=AccountToken.Purpose.SETUP)
            if setup_tokens.filter(used_at=None, expires_at__gt=timezone.now()).exists():
                raise CommandError(
                    "A setup link is already outstanding and has not expired; nothing was changed."
                )
            # Abandoned setup (token expired unused): drop that pending admin so the name is free.
            abandoned = User.objects.filter(
                is_active=False,
                is_superuser=True,
                tokens__in=setup_tokens,
            ).exclude(tokens__in=setup_tokens.filter(used_at__isnull=False))
            for pending in abandoned.distinct():
                pending.delete()

            user = User(
                username=options["username"],
                email=options["email"],
                is_active=False,
                is_staff=True,
                is_superuser=True,
                is_emergency_admin=True,
            )
            user.set_unusable_password()
            try:
                user.full_clean()
            except ValidationError as exc:
                raise CommandError("; ".join(exc.messages)) from None
            user.save()
            track(user, None)
            # The only source of administrator authority; inert until the user is active.
            grant = Grant.objects.create(user=user, role=Role.objects.get(key=ADMINISTRATOR))
            log_history(user, None, f"{grant.words} granted")
            raw = issue_token(user, AccountToken.Purpose.SETUP)
            audit.record(None, "setup_admin.created", user, detail={"username": user.username})

        self.stdout.write(
            f"Setup link (valid 30 minutes, single use):\n{settings.SHISO_BASE_URL}/setup/{raw}"
        )
