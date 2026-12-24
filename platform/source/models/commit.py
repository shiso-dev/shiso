from django.db import models

from source.models.branch import Branch
from source.models.repository import Repository


class Commit(models.Model):
    """What the author wrote is plain, shortened text (`rules.plain`)."""

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="commits")
    number = models.CharField(max_length=40)
    title = models.CharField(max_length=200, blank=True)
    author = models.CharField(max_length=200, blank=True)
    committed_at = models.DateTimeField()
    branches = models.ManyToManyField(Branch, through="BranchCommit", related_name="commits")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["repository", "number"], name="commit_number_uniq")
        ]

    def __str__(self) -> str:
        return self.number[:10]
