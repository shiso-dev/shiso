from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from base.accounts.models.user import User

API_TOKEN_DEFAULT_LIFETIME = timedelta(days=90)


API_TOKEN_MAX_LIFETIME = timedelta(days=365)


def _default_token_expiry() -> datetime:
    return timezone.now() + API_TOKEN_DEFAULT_LIFETIME


class ApiToken(models.Model):
    """Bearer token of a service account: `shiso_<prefix>_<secret>`, shown once at issue.

    Only the SHA-256 of the whole token is stored; `prefix` (public) finds the row.
    """

    service_account = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_tokens")
    prefix = models.CharField(max_length=8, unique=True)
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    expires_at = models.DateTimeField(default=_default_token_expiry)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
