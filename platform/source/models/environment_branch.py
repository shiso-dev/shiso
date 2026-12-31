from typing import Any

from django.db import models

from base.tenancy.models import Environment, Project
from source.models.branch import Branch
from source.models.repository import Repository


class EnvironmentBranch(models.Model):
    """The branch an environment takes its code from: one of its own project's main repository.
    PostgreSQL holds that with composite foreign keys over the last three fields (migration 0005),
    so nothing that writes past the API can give an environment another client's code."""

    environment = models.OneToOneField(
        Environment,
        on_delete=models.CASCADE,
        related_name="code_branch",
        error_messages={"unique": "This environment has a branch already."},
    )
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name="environments")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+", editable=False)
    repository = models.ForeignKey(
        Repository, on_delete=models.PROTECT, related_name="environments", editable=False
    )
    use = models.CharField(max_length=10, default=Repository.Use.MAIN, editable=False)

    class Meta:
        verbose_name_plural = "environment branches"
        constraints = [
            models.CheckConstraint(condition=models.Q(use="main"), name="environmentbranch_main")
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.project_id = self.environment.project_id
        self.repository_id = self.branch.repository_id
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return str(self.branch)
