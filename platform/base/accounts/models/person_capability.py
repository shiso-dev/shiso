from django.db import models

from base.accounts import permission_files
from base.accounts.models.user import User


class PersonCapability(models.Model):
    """One person's level for one capability instead of their role's (decision 0135).

    No row means "Same as role". It applies to every one of the person's access lines and only
    within what those lines grant (authority.py reads it with the role level).
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="capability_overrides")
    capability = models.CharField(max_length=40, validators=[permission_files.validate_key])
    level = models.CharField(max_length=30, validators=[permission_files.validate_level])

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "capability"], name="personcapability_uniq")
        ]
