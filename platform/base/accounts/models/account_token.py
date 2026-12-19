from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from base.accounts.models.user import User

SETUP_TOKEN_LIFETIME = timedelta(minutes=30)


def _default_expiry() -> datetime:
    return timezone.now() + SETUP_TOKEN_LIFETIME


class AccountToken(models.Model):
    """Single-use, expiring activation link. Only the SHA-256 of the raw token is stored.

    `setup` activates the first administrator; `invite` activates an invited user (its life is the
    setting base.invite_link_hours). Each purpose is served from its own URL and never accepted
    at the other.
    """

    pruned_when_unusable = True  # `prune_expired_rows` deletes it 30 days after it stops (0178)

    class Purpose(models.TextChoices):
        SETUP = "setup"
        INVITE = "invite"

    token_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tokens")
    purpose = models.CharField(max_length=10, choices=Purpose.choices, default=Purpose.SETUP)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=_default_expiry)
    used_at = models.DateTimeField(null=True, blank=True)

    def is_valid(self) -> bool:
        return self.used_at is None and self.expires_at > timezone.now()
