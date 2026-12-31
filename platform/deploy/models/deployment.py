from django.db import models

from base.accounts.models import User
from base.tenancy.models import Environment
from fleet.operations.models import Operation
from source.models import Commit


class Deployment(models.Model):
    """One commit on one environment: what the deploy would do, as the last check found it. Kept as
    long as the environment."""

    class State(models.TextChoices):
        CHECKING = "checking"
        READY = "ready"
        FAILED = "failed"

    status_look = {
        "state": {
            "checking": ("info", "running"),
            "ready": ("success", "check"),
            "failed": ("danger", "cross"),
        }
    }

    environment = models.ForeignKey(Environment, on_delete=models.CASCADE, related_name="+")
    commit = models.ForeignKey(Commit, null=True, on_delete=models.SET_NULL, related_name="+")
    # The commit's own words, which stay when SHISO forgets the commit.
    commit_number = models.CharField(max_length=40)
    commit_title = models.CharField(max_length=200, blank=True)
    content_number = models.CharField(max_length=64, blank=True)
    requested_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    state = models.CharField(max_length=10, choices=State.choices, default=State.CHECKING)
    # The check asked for last; an answer to an earlier one is not looked at.
    operation = models.ForeignKey(Operation, null=True, on_delete=models.PROTECT, related_name="+")
    failure = models.TextField(blank=True)
    plan = models.JSONField(default=dict)  # `planning.build`
    plan_version = models.PositiveIntegerField(default=0)
    plan_digest = models.CharField(max_length=64, blank=True)
    ticks = models.JSONField(default=dict)  # what a person changed: `planning.present`
    # The server's mark of odoo.conf, for the signed order. The mark of a file with passwords is a
    # secret's hash: in no answer, log or audit row.
    conf_fingerprint = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    checked_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.commit_number[:10]} on environment {self.environment_id}"
