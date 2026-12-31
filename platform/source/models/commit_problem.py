from django.db import models

from source.models.commit import Commit


class CommitProblem(models.Model):
    """What is wrong with a commit itself. What depends on something else, such as the version of an
    environment's Odoo, is worked out when it is shown (`source/commit_problems.py`)."""

    commit = models.ForeignKey(Commit, on_delete=models.CASCADE, related_name="problems")
    kind = models.CharField(max_length=30)  # one of `commit_problems.KINDS`
    file = models.CharField(max_length=1050, blank=True)
    text = models.TextField()
    what_to_do = models.TextField()
    stops = models.BooleanField()  # a deploy; else it is only a remark

    def __str__(self) -> str:
        return self.kind
