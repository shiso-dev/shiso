from datetime import timedelta

from django.db import models

from backup.models.backup import Backup
from backup.models.repository import Repository
from base.backup_storage import keys
from base.backup_storage.models import Destination
from base.backup_storage.services import KEPT_LONGEST_DAYS
from fleet.operations.models import Operation

# How long after its backup ended every file of a locked store must stay locked, at the least. A day
# less than the longest keeping: a month's store holds files of its first day.
LOCK_AT_LEAST = timedelta(days=KEPT_LONGEST_DAYS - 1)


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
    unseen_why = models.CharField(max_length=20, blank=True)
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
    def in_its_own_store() -> models.Q:
        """Copies in their environment's own store, on a destination of its client or of
        everybody: only those does SHISO look for. Of a deleted environment only the store still
        says whose."""
        deleted = models.Q(backup__environment=None)
        mine = models.Q(destination__client=None) | models.Q(
            destination__client=models.F("backup__environment__client")
        )
        same = models.Q(repository__environment=models.F("backup__environment"))
        same |= deleted & models.Q(repository__environment=None)
        return (mine | deleted) & same & models.Q(repository__destination=models.F("destination"))

    @staticmethod
    def needing_no_lock() -> models.Q:
        """One client's own store that has no month; every other one needs a lock on every file."""
        return models.Q(repository__period=keys.ALWAYS, destination__client__isnull=False)

    @staticmethod
    def counting() -> models.Q:
        """The copies that count, as `counts` says it of one."""
        locked = models.Q(
            repository__locks_looked_at__gte=models.F("checked_at"),
            repository__in=Repository.looked_lately(),
            repository__locked_at_least_until__gte=models.F("backup__received_at") + LOCK_AT_LEAST,
        ) & ~models.Q(repository__closed_why=Repository.NOT_LOCKED)
        return models.Q(
            models.Q(destination__kind="local") | models.Q(seen_at__isnull=False),
            BackupCopy.needing_no_lock() | locked,
            state=BackupCopy.State.STORED,
            unseen_since=None,
        )

    @property
    def counts(self) -> bool:
        """Whether this copy makes its backup usable. A folder is its own server's to see."""
        store = self.repository
        return (
            self.state == self.State.STORED
            and (self.destination.kind == "local" or self.seen_at is not None)
            and self.unseen_since is None
            and store is not None
            and (
                (store.period == keys.ALWAYS and self.destination.client_id is not None)
                or self._locked_long_enough(store)
            )
        )

    def _locked_long_enough(self, store: Repository) -> bool:
        """A whole look since the copy ended saw every file locked, for as long as it is kept."""
        looked, until = store.locks_looked_at, store.locked_at_least_until
        ended, heard = self.checked_at, self.backup.received_at
        if looked is None or until is None or ended is None or heard is None:
            return False
        sound = store.closed_why != Repository.NOT_LOCKED
        lately = Repository.looked_lately().filter(pk=store.pk).exists()
        return sound and lately and looked >= ended and until >= heard + LOCK_AT_LEAST

    def __str__(self) -> str:
        return f"{self.backup}, {self.destination_id}"
