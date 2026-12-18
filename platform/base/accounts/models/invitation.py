from typing import ClassVar

from django.db import models
from django.utils import timezone

from base.accounts.models.account_token import AccountToken


class PendingInvitations(models.Manager["Invitation"]):
    """Invitation tokens that can still be used: unused, unexpired, for a person not yet active."""

    def get_queryset(self) -> models.QuerySet["Invitation"]:
        return (
            super()
            .get_queryset()
            .filter(
                purpose=AccountToken.Purpose.INVITE,
                used_at__isnull=True,
                expires_at__gt=timezone.now(),
                user__is_active=False,
            )
            .select_related("user")
        )


class Invitation(AccountToken):
    """A pending invitation: its own model ID for the access rows and the record rule; it has
    no table."""

    objects: ClassVar[PendingInvitations] = PendingInvitations()

    class Meta:
        proxy = True
