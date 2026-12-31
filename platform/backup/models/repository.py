from django.db import models

from base.backup_storage.models import Destination
from base.backup_storage.services import proven_since
from base.tenancy.models import Environment
from base.vault import services as vault


class Repository(models.Model):
    """The store of one environment on one destination: what lies in it opens with one password,
    which is calculated from the recovery key and `path` and lies in the vault. On locked storage
    each month has its own, because nothing can be cleaned up inside one."""

    pruned_when_unusable = True  # `prune_expired_rows`, some time after `expires_at`

    @staticmethod
    def looked_lately() -> "models.QuerySet[Repository]":
        """The stores whose last whole look at the locks still counts."""
        return Repository.objects.filter(locks_looked_at__gte=proven_since())

    # why a store is closed; `BackupCopy.unseen_why` says the same words
    NOT_LOCKED, LOCK_SHORT = "not_locked", "lock_short"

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
    # when the first of two answers said that there is no store
    no_store_since = models.DateTimeField(null=True)
    # one environment's stores on a destination for one period: a closed one is followed by the next
    number = models.PositiveIntegerField(default=1)
    # the newest file whose lock was asked; that second is asked again
    lock_seen_through = models.DateTimeField(null=True)
    # over the versions older than that: a change there means every file is asked again
    lock_seen_sum = models.CharField(max_length=64, blank=True)
    locks_failed_at = models.DateTimeField(null=True)
    locked_at_least_until = models.DateTimeField(null=True)  # the earliest end among its files
    locks_looked_at = models.DateTimeField(null=True)  # the start of the last whole look
    locks_tried_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)  # takes nothing new
    closed_why = models.CharField(max_length=12, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["environment", "destination", "key", "period", "number"],
                name="backup_one_store",
            )
        ]

    def __str__(self) -> str:
        return self.path

    @property
    def secret_name(self) -> str:
        return f"{vault.RESERVED}backup.repository.{self.pk}"
