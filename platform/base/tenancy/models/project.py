from django.db import models

from base.configurable import PROJECT, Configurable
from base.tenancy.models.client import Client
from base.tracking import Trackable


class Project(Trackable, Configurable, models.Model):
    settings_level = PROJECT
    settings_parents = ("client",)

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="projects")
    name = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["client", "name"],
                name="project_client_name_uniq",
                violation_error_message="This client already has a project with this name.",
            ),
            # Target of the composite foreign key from Environment (see migration 0001).
            models.UniqueConstraint(fields=["id", "client"], name="project_id_client_uniq"),
        ]
