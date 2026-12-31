from django.core.validators import RegexValidator
from django.db import models

NAME = RegexValidator(
    r"^[a-z][a-z0-9_.-]*$", "Lower case letters, digits, dots, dashes and underscores."
)


class Secret(models.Model):
    """A named secret (an SMTP password, a webhook signing key). Write-only: `ciphertext` is
    Fernet-encrypted with the vault key and is never in any serializer; code reads a value only
    through `base.vault.services.get`."""

    # room for the longest of SHISO's own: a channel's header, under the reserved start
    name = models.CharField(max_length=150, unique=True, validators=[NAME])
    description = models.CharField(max_length=200, blank=True)
    ciphertext = models.TextField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name
