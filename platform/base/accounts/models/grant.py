from django.db import models

from base.accounts.models.role import Role
from base.accounts.models.user import User
from base.tenancy.models import Client, Environment, Project


class Grant(models.Model):
    """A role for a user, limited to one client, project or environment, or to only what the
    person adds (`only_added`, which reaches nothing by itself).

    A grant with none of these is Everything, valid only for the administrator role (checked in
    services.create_grant).
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="grants")
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="grants")
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.PROTECT)
    environment = models.ForeignKey(Environment, null=True, blank=True, on_delete=models.PROTECT)
    only_added = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="grant_at_most_one_scope",
                condition=(
                    models.Q(client__isnull=True, project__isnull=True)
                    | models.Q(client__isnull=True, environment__isnull=True)
                    | models.Q(project__isnull=True, environment__isnull=True)
                ),
            ),
            models.CheckConstraint(
                name="grant_only_added_has_no_scope",
                condition=models.Q(only_added=False)
                | models.Q(client__isnull=True, project__isnull=True, environment__isnull=True),
            ),
        ]
