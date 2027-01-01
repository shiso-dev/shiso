from django.db import models
from django.db.models import Q

from base.tenancy.models import Environment
from discovery.models import Resource
from fleet.operations.models import Operation


class Backup(models.Model):
    """One backup of one database and its files. It keeps the names of what it belongs to, and
    outlives its operation."""

    class Type(models.TextChoices):
        MANUAL = "manual"
        SCHEDULED = "scheduled"
        BEFORE_DEPLOY = "before_deploy", "Before deploy"
        BEFORE_RESTORE = "before_restore", "Before restore"

    class State(models.TextChoices):
        RUNNING = "running"
        CAPTURED = "captured", "On its own server only"  # finished, no checked copy elsewhere yet
        UNSURE = "unsure", "May be deleted"  # finished, and a later run can have deleted it
        USABLE = "usable"
        LOST = "lost", "No copy left"  # gone from its server and from the storage
        FAILED = "failed"
        EXPIRED = "expired"

    pruned_when_unusable = True  # `prune_expired_rows`, some time after `expires_at`

    environment = models.ForeignKey(
        Environment, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    environment_name = models.CharField(max_length=200)
    project_name = models.CharField(max_length=200)
    client_name = models.CharField(max_length=200)
    database = models.ForeignKey(Resource, null=True, on_delete=models.SET_NULL, related_name="+")
    database_name = models.CharField(max_length=63)
    odoo_version = models.CharField(max_length=20, blank=True)  # both as the last scan saw them
    release = models.CharField(max_length=500, blank=True)  # the folders or image of the code
    type = models.CharField(max_length=20, choices=Type.choices, default=Type.MANUAL)
    state = models.CharField(max_length=20, choices=State.choices, default=State.RUNNING)
    # What the job said at its end; checked by `answers.end`. No default: nobody guesses it.
    complete = models.BooleanField(null=True)
    name = models.CharField(max_length=40, blank=True)  # of its folder on the server
    manifest_sha256 = models.CharField(max_length=64, blank=True)
    files = models.PositiveIntegerField(default=0)
    bytes = models.BigIntegerField(default=0)
    missing = models.PositiveIntegerField(default=0)
    damaged = models.PositiveIntegerField(default=0)
    left_out = models.PositiveIntegerField(default=0)  # whole tables that are not in the dump
    error = models.CharField(max_length=40, blank=True)  # a word of `texts.ERRORS`
    # With `unsent_backup_waiting`: the finished backup on the server that was in the way.
    unsent = models.CharField(max_length=40, blank=True)
    # What Odoo had written about its Enterprise subscription. None: an agent from before.
    enterprise = models.BooleanField(null=True)  # whether it is installed
    enterprise_until = models.DateField(null=True)
    enterprise_reason = models.CharField(max_length=10, blank=True)  # `answers.REASONS`, "unknown"
    odoo_checked_at = models.DateTimeField(null=True)  # the last run of Odoo's own weekly check
    odoo_id = models.CharField(max_length=64, blank=True)  # `answers`: a hash, for comparing only
    data_as_of = models.DateTimeField(null=True)  # by the server's clock
    received_at = models.DateTimeField(null=True)  # by SHISO's: the one that counts
    created_at = models.DateTimeField(auto_now_add=True)
    # When SHISO gave out its start, under the lease of the service: runs follow one another in this
    # order, also on the server. Empty while it waits.
    started_at = models.DateTimeField(null=True)
    expires_at = models.DateTimeField(null=True)  # since when nothing stands behind the row
    operation = models.ForeignKey(
        Operation, null=True, on_delete=models.PROTECT, related_name="+"
    )  # let go when the operation is pruned
    step_id = models.CharField(max_length=64)
    # Which run of the job it was, and how far SHISO has read what the job wrote.
    run = models.CharField(max_length=32, blank=True)
    cursor = models.CharField(max_length=512, blank=True)
    # The next run after it, or the one in its way, that SHISO did not start.
    foreign_run = models.CharField(max_length=32, blank=True)
    foreign_cursor = models.CharField(max_length=512, blank=True)
    foreign_at = models.DateTimeField(null=True)

    status_look = {
        "state": {
            "running": ("info", "running"),
            "captured": ("warning", "warning"),
            "unsure": ("warning", "warning"),
            "usable": ("success", "check"),
            "lost": ("danger", "cross"),
            "failed": ("danger", "cross"),
            "expired": ("neutral", "clock"),
        }
    }

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["operation", "step_id"], name="backup_one_per_step"),
            models.UniqueConstraint(
                fields=["environment", "name"], condition=~Q(name=""), name="backup_name_uniq"
            ),
            # A finished backup says whether it is complete; one that is not finished says nothing.
            models.CheckConstraint(
                name="backup_end_says_what_it_is",
                condition=Q(
                    state__in=("running", "failed"),
                    complete__isnull=True,
                    name="",
                    manifest_sha256="",
                )
                | Q(
                    ~Q(name=""),
                    state__in=("captured", "unsure", "usable", "lost", "expired"),
                    complete__isnull=False,
                    manifest_sha256__regex=r"^[0-9a-f]{64}$",
                    started_at__isnull=False,
                    data_as_of__isnull=False,
                    received_at__isnull=False,
                ),
            ),
            models.CheckConstraint(
                name="backup_complete_lacks_nothing",
                condition=Q(complete__isnull=True)
                | Q(complete=True, missing=0, damaged=0, left_out=0)
                | Q(complete=False) & ~Q(missing=0, damaged=0, left_out=0),
            ),
        ]
        indexes = [
            models.Index(fields=["database", "-started_at"], name="backup_newest_of_database")
        ]

    def __str__(self) -> str:
        return f"{self.database_name}, {self.environment_name}"
