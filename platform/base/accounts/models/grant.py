from django.db import models
from django.utils import timezone

from base.accounts.models.role import Role
from base.accounts.models.user import User
from base.tenancy.models import Client, Environment, Project


class Grant(models.Model):
    """A role for a user, optionally limited to one client, project or environment.

    An unscoped grant is valid only for the administrator role (checked in services.create_grant).
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="grants")
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="grants")
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.PROTECT)
    environment = models.ForeignKey(Environment, null=True, blank=True, on_delete=models.PROTECT)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    @property
    def scope_label(self) -> str:
        for kind in ("client", "project", "environment"):
            if (scope := getattr(self, kind)) is not None:
                return f"{scope.name} ({kind})"
        return "Everything"

    @property
    def words(self) -> str:
        """Role and where it applies, for example "Developer on Acme (client)"."""
        where = self.scope_label
        return self.role.name if where == "Everything" else f"{self.role.name} on {where}"

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= timezone.now()

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="grant_at_most_one_scope",
                condition=(
                    models.Q(client__isnull=True, project__isnull=True)
                    | models.Q(client__isnull=True, environment__isnull=True)
                    | models.Q(project__isnull=True, environment__isnull=True)
                ),
            )
        ]
