from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from base.accounts.models.user import User
from base.configuration.values import settings_value


def token_lifetimes() -> tuple[timedelta, timedelta]:
    """(default, longest) life of an API token, from the settings; the default never exceeds the
    longest."""
    longest = timedelta(days=int(settings_value("base.api_token_max_days")))
    return min(timedelta(days=int(settings_value("base.api_token_default_days"))), longest), longest


def _default_token_expiry() -> datetime:
    return timezone.now() + token_lifetimes()[0]


class ApiToken(models.Model):
    """Bearer token of a service account: `shiso_<prefix>_<secret>`, shown once at issue.

    Only the SHA-256 of the whole token is stored; `prefix` (public) finds the row.
    """

    pruned_when_unusable = True  # `prune_expired_rows` deletes it 30 days after it stops (0178)

    status_look = {  # the words of `status`
        "status": {
            "Active": ("success", "check"),
            "Revoked": ("neutral", "cross"),
            "Expired": ("neutral", "clock"),
            "Account inactive": ("neutral", "cross"),
            "Owner inactive": ("neutral", "cross"),
        }
    }

    service_account = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_tokens")
    prefix = models.CharField(max_length=8, unique=True)
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    expires_at = models.DateTimeField(default=_default_token_expiry)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    @property
    def status(self) -> str:
        """One word for the token. With any other word than "Active" the server refuses it."""
        if self.revoked_at is not None:
            return "Revoked"
        if self.expires_at <= timezone.now():
            return "Expired"
        if not self.service_account.is_active:
            return "Account inactive"
        owner = self.service_account.service_account_owner
        return "Active" if owner is not None and owner.is_active else "Owner inactive"
