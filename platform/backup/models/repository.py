from django.db import models

from base.backup_storage.models import Destination
from base.tenancy.models import Environment
from base.vault import services as vault


class Repository(models.Model):
    """The store of one environment on one destination: what lies in it opens with one password,
    which is calculated from the recovery key and `path` and lies in the vault. On locked storage
    each month has its own, because nothing can be cleaned up inside one."""

    pruned_when_unusable = True  # `prune_expired_rows`, some time after `expires_at`

    environment = models.ForeignKey(
        Environment, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    destination = models.ForeignKey(Destination, on_delete=models.PROTECT, related_name="+")
    key = models.CharField(max_length=16)  # the fingerprint of its recovery key
    period = models.CharField(max_length=7)  # "2026-12", or `keys.ALWAYS`
    # Without the destination's folder. As it was made: working it out again can give another one.
    path = models.CharField(max_length=200, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    ready_at = models.DateTimeField(null=True)  # its password is in the vault
    given_at = models.DateTimeField(null=True)  # first given to a server; nothing is in it before
    # A backup was once stored in it: from then on a store that is not there is never made again.
    stored_at = models.DateTimeField(null=True)
    # Since when nothing is in it any more; with it the recovery key is no longer needed.
    expires_at = models.DateTimeField(null=True)
    looked_at = models.DateTimeField(null=True)  # its last complete list
    look_tried_at = models.DateTimeField(null=True)
    # Snapshots of the last complete list that no copy names; SHISO never touches them.
    unknown_snapshots = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["environment", "destination", "key", "period"], name="backup_one_store"
            )
        ]

    def __str__(self) -> str:
        return self.path

    @property
    def secret_name(self) -> str:
        return f"{vault.RESERVED}backup.repository.{self.pk}"
