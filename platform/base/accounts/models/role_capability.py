from django.db import models

from base.accounts import permission_files
from base.accounts.models.role import Role


class RoleCapability(models.Model):
    """What a role may do with one capability, as a level.

    Levels (cell -> level mapping of access-permissions-proposal.md, "Approved starting
    defaults"; every non-administrator level is limited to explicitly assigned scope):

    - none: "No", "No by default"
    - request: "Request" (may ask; does not grant permission to execute or approve)
    - all: administrator cells "All", "All, sensitive reads controlled", "Yes",
      "Yes, subject to operation gates", "Explicit selected DB identity", "Administrator only"
    - assigned: "Assigned", "Assigned technical logs", "Assigned, subject to approval policy",
      "Assigned, with production-data grant where needed",
      "Assigned, subject to impact/maintenance rules", and a non-administrator "Yes"
    - assigned_nonprod: "Non-production", "Assigned non-production",
      "Assigned non-production sources"
    - assigned_readonly: "Assigned read-only database role by default"
    - assigned_nonprod_readonly: "Assigned non-production, read-only role by default"
    - sanitized: "Assigned sanitized summaries"
    - own: "Own assigned environments", "Own status summaries", "Own assigned staging"

    `note` keeps the original cell text, so conditions such as "subject to approval policy" or
    "read-only role by default" are not lost; later packets enforce them.
    """

    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="capabilities")
    capability = models.CharField(max_length=40, validators=[permission_files.validate_key])
    level = models.CharField(max_length=30, validators=[permission_files.validate_level])
    note = models.CharField(max_length=200, blank=True)

    natural_key_fields = ("role", "capability")

    class Meta:
        verbose_name = "role permission"
        verbose_name_plural = "role permissions"
        constraints = [
            models.UniqueConstraint(fields=["role", "capability"], name="rolecapability_uniq")
        ]
