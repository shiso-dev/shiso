from django.db import models

from backup.models.backup import Backup
from backup.models.repository import Repository
from base.backup_storage import keys
from base.backup_storage.models import Destination
from fleet.operations.models import Operation


class BackupCopy(models.Model):
    """One backup on one destination. "stored" is the server's word, once the job has read it back
    there; what it is worth says `counts`. Nothing removes it."""

    class State(models.TextChoices):
        WAITING = "waiting"
        SENDING = "sending"
        STORED = "stored"
        FAILED = "failed"
        UNHEARD = "unheard", "Not heard"
        MISSING = "missing"  # SHISO's own list of its store did not show it

    backup = models.ForeignKey(Backup, on_delete=models.CASCADE, related_name="copies")
    destination = models.ForeignKey(Destination, on_delete=models.PROTECT, related_name="+")
    state = models.CharField(max_length=10, choices=State.choices, default=State.WAITING)
    operation = models.ForeignKey(
        Operation, null=True, on_delete=models.PROTECT, related_name="+"
    )  # of the last attempt; let go when the operation is pruned
    error = models.CharField(max_length=40, blank=True)  # a word of `texts.SEND_ERRORS`
    code = models.CharField(max_length=20, blank=True)  # with `storage`: a word of `texts.CODES`
    retries = models.PositiveSmallIntegerField(default=0)  # attempts that SHISO began again itself
    retry_at = models.DateTimeField(null=True)  # not before
    snapshot = models.CharField(max_length=64, blank=True)  # restic's, once it was read back
    checked_at = models.DateTimeField(null=True)
    repository = models.ForeignKey(
        Repository, null=True, on_delete=models.PROTECT, related_name="+"
    )  # the store it was sent to
    seen_at = models.DateTimeField(null=True)  # SHISO itself found it there
    unseen_since = models.DateTimeField(null=True)  # SHISO could not look, since then
    unseen_why = models.CharField(max_length=12, blank=True)
    look_tried_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["backup", "destination"], name="backup_one_copy"),
            models.CheckConstraint(
                name="backup_copy_stored_was_read_back",
                condition=~models.Q(state="stored")
                | (~models.Q(snapshot="") & models.Q(checked_at__isnull=False)),
            ),
        ]

    @staticmethod
    def counting() -> models.Q:
        """The copies that count, as `counts` says it of one."""
        return models.Q(
            models.Q(destination__kind="local") | models.Q(seen_at__isnull=False),
            state=BackupCopy.State.STORED,
            unseen_since=None,
            repository__period=keys.ALWAYS,
            destination__client__isnull=False,
        )

    @property
    def counts(self) -> bool:
        """Whether this copy makes its backup usable. A folder is its own server's to see."""
        # until the locks of a store's files are seen: only one client's store that has no month
        return (
            self.state == self.State.STORED
            and (self.destination.kind == "local" or self.seen_at is not None)
            and self.unseen_since is None
            and self.repository is not None
            and self.repository.period == keys.ALWAYS
            and self.destination.client_id is not None
        )

    def __str__(self) -> str:
        return f"{self.backup}, {self.destination_id}"
