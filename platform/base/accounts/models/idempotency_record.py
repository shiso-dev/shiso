from django.db import models

from base.accounts.models.user import User


class IdempotencyRecord(models.Model):
    """The first successful response to a request that carried an Idempotency-Key (0133).

    One row per (user, key). `payload` is the Fernet-encrypted JSON of status, body and headers
    (under the idempotency key of `base.vault.crypto`, not the MFA key), because a body can hold a
    one-time secret (invitation link, API token). It is empty while the first request is still
    running; a row that never got a payload cannot be committed.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="idempotency_records")
    key = models.CharField(max_length=200)
    request_hash = models.CharField(max_length=64)
    payload = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "key"], name="idempotency_user_key_unique")
        ]
