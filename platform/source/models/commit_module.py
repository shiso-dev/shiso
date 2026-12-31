from django.db import models

from source.models.commit import Commit


class CommitModule(models.Model):
    """An Odoo module in a commit or its submodules, as its manifest says. Plain text all of it."""

    commit = models.ForeignKey(Commit, on_delete=models.CASCADE, related_name="modules")
    folder = models.CharField(max_length=1001)  # a submodule's path and one in it
    name = models.CharField(max_length=500)
    position = models.PositiveIntegerField()  # in the order in which Odoo looks for modules
    hidden = models.BooleanField(default=False)  # another copy comes first
    manifest = models.CharField(max_length=20)
    broken = models.BooleanField(default=False)  # its manifest cannot be read
    version = models.CharField(max_length=200, blank=True)
    licence = models.CharField(max_length=200, blank=True)
    depends = models.JSONField(default=list)
    python = models.JSONField(default=list)
    system = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["commit", "folder"], name="commitmodule_folder_uniq")
        ]

    def __str__(self) -> str:
        return self.name
