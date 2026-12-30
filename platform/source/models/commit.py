from django.db import models

from source.models.branch import Branch
from source.models.repository import Repository


class Commit(models.Model):
    """What the author wrote is plain, shortened text (`rules.plain`). What the commit holds is read
    once (`source/reading.py`)."""

    STATES = {
        "unread": ("neutral", "clock", "Not read yet"),
        "reading": ("neutral", "clock", "Reading"),
        "waiting": ("warning", "warning", "Waiting for a submodule"),
        "ready": ("success", "check", "Ready"),
        "problems": ("danger", "cross", "Has problems"),
    }
    status_look = {
        "state": STATES,
        "state_label": {words: (tone, icon) for tone, icon, words in STATES.values()},
    }

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="commits")
    number = models.CharField(max_length=40)
    title = models.CharField(max_length=200, blank=True)
    author = models.CharField(max_length=200, blank=True)
    committed_at = models.DateTimeField()
    branches = models.ManyToManyField(Branch, through="BranchCommit", related_name="commits")
    state = models.CharField(
        max_length=10, choices=[(key, look[2]) for key, look in STATES.items()], default="unread"
    )
    asked_at = models.DateTimeField(null=True)  # since when it is to be read, the last time
    # A read that took too long is tried again (`source.reading.RETRY_AFTER`).
    tries = models.PositiveSmallIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)
    # Rows of `source.reading.Place` and `git_client.Requirement`.
    submodules = models.JSONField(default=list)
    requirements = models.JSONField(default=list)
    # Set when it is first asked for (`source.compare`).
    content_number = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["repository", "number"], name="commit_number_uniq")
        ]

    def __str__(self) -> str:
        return self.number[:10]
