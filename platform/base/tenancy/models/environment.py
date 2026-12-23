from django.db import models

from base.configurable import ENVIRONMENT, Configurable
from base.tenancy.models.client import Client
from base.tenancy.models.project import Project
from base.tracking import Trackable


class Environment(Trackable, Configurable, models.Model):
    settings_level = ENVIRONMENT
    settings_parents = ("project", "client")

    class Kind(models.TextChoices):
        PRODUCTION = "production"
        STAGING = "staging"
        DEVELOPMENT = "development"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="environments")
    # Denormalised; the composite FK environment_project_client_fk makes PostgreSQL enforce
    # client_id == project.client_id (Django has no composite foreign keys, so it is raw SQL).
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="environments")
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=Kind.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "name"], name="environment_project_name_uniq"
            )
        ]
