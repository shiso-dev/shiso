from django.db import models

from backup.models.backup import Backup
from base.backup_storage.models import Destination
from fleet.operations.models import Operation


class BackupCopy(models.Model):
    """One backup on one destination. It is "stored" only once the job has read it back there; only
    then may the copy on the server be counted as removable. Nothing removes it."""

    class State(models.TextChoices):
        WAITING = "waiting"
        SENDING = "sending"
        STORED = "stored"
        FAILED = "failed"
        UNHEARD = "unheard", "Not heard"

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

    def __str__(self) -> str:
        return f"{self.backup}, {self.destination_id}"
