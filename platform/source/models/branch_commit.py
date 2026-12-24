from django.db import models

from source.models.branch import Branch
from source.models.commit import Commit


class BranchCommit(models.Model):
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE)
    commit = models.ForeignKey(Commit, on_delete=models.CASCADE)
    gone = models.BooleanField(default=False)  # a force push took it off the branch

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["branch", "commit"], name="branchcommit_uniq")
        ]
