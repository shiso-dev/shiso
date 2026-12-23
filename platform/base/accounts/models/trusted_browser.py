from django.db import models
from django.utils import timezone

from base.accounts.models.user import User


class TrustedBrowser(models.Model):
    """One browser that skipped the sign-in code on purpose (decision 0138).

    The browser holds a random token in its own cookie; only the SHA-256 of it is stored.
    """

    pruned_when_unusable = True  # `prune_expired_rows` deletes it 30 days after it stops (0178)

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="trusted_browsers")
    token_hash = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
