from django.db import models, transaction

from base.vault import services as vault
from base.vault.models import Secret


class MailServer(models.Model):
    """One outgoing mail server, as Odoo's `ir.mail_server`. Mail goes through the first active one
    by `sequence`. The password is in the vault, never here: `set_password` is the only way in and
    `password` the only way out (inside a send)."""

    class Security(models.TextChoices):
        NONE = "none", "None"
        STARTTLS = "starttls", "STARTTLS"
        SSL = "ssl", "SSL"

    name = models.CharField(max_length=100, unique=True)
    host = models.CharField(max_length=255)
    port = models.PositiveIntegerField(default=587)
    security = models.CharField(max_length=10, choices=Security.choices, default=Security.STARTTLS)
    user = models.CharField(max_length=255, blank=True)
    from_address = models.EmailField()
    timeout = models.PositiveIntegerField(default=10)
    sequence = models.PositiveIntegerField(default=10)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sequence", "id"]

    def __str__(self) -> str:
        return self.name

    @property
    def secret_name(self) -> str:
        return f"{vault.RESERVED}base.mail_server.{self.pk}.password"

    @property
    def password(self) -> str:
        """Write-only: always blank; an audit row can say it changed, never what it is."""
        return ""

    def set_password(self, value: str, actor: object = None) -> None:
        vault.store(actor, self.secret_name, value, f"mail server {self.name}")  # type: ignore[arg-type]

    def read_password(self) -> str:
        try:
            return vault.get(self.secret_name)
        except Secret.DoesNotExist:
            return ""

    def remove_password(self, actor: object = None) -> None:
        secret = Secret.objects.filter(name=self.secret_name).first()
        if secret is not None:
            vault.remove(actor, secret)  # type: ignore[arg-type]

    def has_password(self) -> bool:
        return Secret.objects.filter(name=self.secret_name).exists()

    def delete(self, *args: object, **kwargs: object) -> tuple[int, dict[str, int]]:
        with transaction.atomic():
            Secret.objects.filter(name=self.secret_name).delete()
            return super().delete(*args, **kwargs)  # type: ignore[arg-type]
