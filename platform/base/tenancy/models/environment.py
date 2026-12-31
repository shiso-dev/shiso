from collections.abc import Callable, Sequence
from typing import Any

from django.db import models, transaction
from rest_framework.request import Request

from base.configurable import ENVIRONMENT, Configurable
from base.tenancy.models.client import Client
from base.tenancy.models.project import Project
from base.tracking import Trackable


class Environment(Trackable, Configurable, models.Model):
    settings_level = ENVIRONMENT
    settings_parents = ("project", "client")
    settings_type = "kind"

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
                fields=["project", "name"],
                name="environment_project_name_uniq",
                violation_error_message="This project already has an environment with this name.",
            )
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """A change of type ends the values it had for the old type, in the same transaction."""
        from base.configuration.services import remove_other_types  # it imports these models

        fields = kwargs.get("update_fields")
        if self._state.adding or (fields is not None and "kind" not in fields):
            return super().save(*args, **kwargs)
        with transaction.atomic():
            stored = Environment._base_manager.select_for_update(no_key=True).filter(pk=self.pk)
            before = stored.values_list("kind", flat=True).first()
            super().save(*args, **kwargs)
            if before not in (None, self.kind):
                remove_other_types(self, self.kind, self.audit_actor)

    @classmethod
    def setting_servers(cls) -> dict[str, Callable[["Environment"], Any]]:
        """Which server is meant for a setting that a server and an environment can both have: by
        key, a function that returns that server, or None while there is none. An environment can
        run on several, and only the module that owns the setting knows. It overrides this and adds
        its own to `super()`."""
        return {}

    @classmethod
    def statuses(cls, records: Sequence["Environment"], request: Request) -> dict[int, str]:
        """How each environment is doing, for the card of its project. `base` cannot tell; a module
        that can overrides this, calls `super()` and adds its own."""
        return {}
