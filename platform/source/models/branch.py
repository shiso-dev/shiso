from django.db import models

from source.models.repository import Repository


class Branch(models.Model):
    """A branch as the Git host had it at the last look. One that is gone there is marked, and goes
    after the days of the setting unless an environment uses it."""

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="branches")
    name = models.CharField(max_length=250)
    commit = models.CharField(max_length=40)  # the number of the newest one
    gone_since = models.DateTimeField(null=True)

    class Meta:
        verbose_name_plural = "branches"
        constraints = [
            models.UniqueConstraint(
                fields=["repository", "name"], name="branch_repository_name_uniq"
            )
        ]

    def __str__(self) -> str:
        return self.name
