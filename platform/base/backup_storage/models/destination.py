import secrets
from typing import Any

from django.db import models, transaction

from base.tenancy.models import Client
from base.vault import services as vault
from base.vault.models import Secret

NOT_TESTED = "Not tested yet."
ON_THE_SERVER = "Whoever controls the server can delete the backups on it."


def new_code() -> str:
    return secrets.token_hex(4)


class Destination(models.Model):
    """A place where backups are kept. Its login is in the vault, under a name made from the id."""

    class Protection(models.TextChoices):
        SAME_SERVER = "same_server", "On the same server"
        CHANGEABLE = "changeable", "Can be changed or deleted"
        UNCHANGEABLE = "unchangeable", "Unchangeable"

    # What says where the storage is and who asks: a new value needs a new test.
    PLACE = (
        "kind", "endpoint", "region", "bucket", "folder", "access_key_id", "allow_private",
    )  # fmt: skip

    name = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=20)  # a key of `kinds.KINDS`; a module can bring more
    # Empty: for every client, once its protection is proven.
    client = models.ForeignKey(
        Client, on_delete=models.PROTECT, null=True, blank=True, related_name="backup_destinations"
    )
    active = models.BooleanField(default=True)
    # In the path of every store made here, for good: a new record is another place.
    code = models.CharField(max_length=8, unique=True, default=new_code, editable=False)
    folder = models.CharField(max_length=500, blank=True)
    endpoint = models.CharField("address", max_length=300, blank=True)
    region = models.CharField(max_length=60, blank=True)
    bucket = models.CharField(max_length=63, blank=True)
    access_key_id = models.CharField("access key ID", max_length=200, blank=True)
    allow_private = models.BooleanField(default=False)
    protection = models.CharField(
        max_length=20,
        choices=Protection.choices,
        default=Protection.CHANGEABLE,
        editable=False,
    )
    protection_reason = models.CharField(max_length=300, blank=True, editable=False)
    protection_seen_at = models.DateTimeField(null=True, editable=False)
    tested_at = models.DateTimeField(null=True, editable=False)
    test_ok = models.BooleanField(null=True, editable=False)
    test_result = models.CharField(max_length=300, blank=True, editable=False)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name

    @property
    def secret_name(self) -> str:
        return f"{vault.RESERVED}base.destination.{self.pk}"

    def place(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.PLACE}

    # Whose and where a store on it is: `stays_because` guards these. The rest of `PLACE` says how
    # to ask (a login must stay replaceable), and the kind never changes.
    STAYS = ("client", "endpoint", "bucket", "folder")

    def stays_because(self) -> str:
        """Why the fields in `STAYS` cannot change now; "" when they can. A module that keeps
        something here overrides it and asks `super()` first."""
        return ""

    def forget_proof(self) -> None:
        """What is known belongs to another place or login."""
        local = self.kind == "local"
        self.protection = (
            self.Protection.SAME_SERVER if local else self.Protection.CHANGEABLE
        )  # fmt: skip
        self.protection_reason = ON_THE_SERVER if local else NOT_TESTED
        self.protection_seen_at = self.tested_at = self.test_ok = None
        self.test_result = ""

    @property
    def secret_key(self) -> str:
        """Write-only: always blank; an audit row can say it changed, never what it is."""
        return ""

    def set_secret(self, value: str, actor: Any = None) -> None:
        vault.store(actor, self.secret_name, value, "The login of a backup destination")

    def read_secret(self) -> str:
        try:
            return vault.get(self.secret_name)
        except Secret.DoesNotExist:
            return ""

    def has_secret(self) -> bool:
        return Secret.objects.filter(name=self.secret_name).exists()

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        name = self.secret_name
        with transaction.atomic():  # a store that still names this record keeps both
            gone = super().delete(*args, **kwargs)
            Secret.objects.filter(name=name).delete()
        return gone
