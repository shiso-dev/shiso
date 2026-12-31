from typing import Any

from django.core.exceptions import ValidationError
from django.db import models, transaction

from base.audit import services as audit
from base.vault import services as vault
from base.vault.models import Secret

HEADER_PREFIX = "header_value_"


class Channel(models.Model):
    """One way of telling people (decision 0170 point 5): a kind from the channel contract and that
    kind's own settings. Signing secrets and header values are in the vault, never here;
    `set_secret` is the only way in, `secret` the only way out (inside a send)."""

    natural_key_fields = ("name",)  # a data file attaches to the row of this name

    name = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=40)
    active = models.BooleanField(default=True)
    # webhook
    timeout = models.PositiveIntegerField(default=10)
    url = models.URLField(max_length=500, blank=True)
    allow_private = models.BooleanField(default=False)

    @classmethod
    def also_same(cls, values: dict[str, Any]) -> models.Q:
        """A data file adds no second email channel: two send every email twice."""
        return models.Q(kind="email") if values.get("kind") == "email" else models.Q()

    def __str__(self) -> str:
        return self.name

    def secret_name(self, field: str) -> str:
        return f"{vault.RESERVED}monitoring.channel.{self.pk}.{field}"

    def set_secret(self, field: str, value: str, actor: Any = None) -> None:
        vault.store(actor, self.secret_name(field), value, f"{self.kind} channel {self.name}")

    def secret(self, field: str) -> str:
        try:
            return vault.get(self.secret_name(field))
        except Secret.DoesNotExist:
            return ""

    def has_secret(self, field: str) -> bool:
        return Secret.objects.filter(name=self.secret_name(field)).exists()

    def extra_header_fields(self) -> list[str]:
        """The secret field names of the extra headers (`header_value_<name>`)."""
        prefix = self.secret_name("")
        names = Secret.objects.filter(name__startswith=self.secret_name(HEADER_PREFIX))
        return [n.removeprefix(prefix) for n in names.values_list("name", flat=True)]

    @property
    def headers(self) -> list[dict[str, str]]:
        """The extra headers as the form's rows: the names only, a value is never read back."""
        return [{"name": f.removeprefix(HEADER_PREFIX)} for f in sorted(self.extra_header_fields())]

    def extra_headers(self) -> dict[str, str]:
        prefix = self.secret_name(HEADER_PREFIX)
        names = Secret.objects.filter(name__startswith=prefix).values_list("name", flat=True)
        return {name.removeprefix(prefix): vault.get(name) for name in names}

    def clean(self) -> None:
        if self.kind == "webhook":
            from monitoring.channels.target_check import TargetRefused, check_target

            try:
                check_target(self.url, allow_private=self.allow_private)
            except TargetRefused as exc:
                raise ValidationError({"url": str(exc)}) from exc

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        with transaction.atomic():
            Secret.objects.filter(name__startswith=self.secret_name("")).delete()
            return super().delete(*args, **kwargs)

    audit_actor: Any = None  # who creates it, set by the API; a row made by code is a system action

    def save(self, *args: Any, **kwargs: Any) -> None:
        created = self._state.adding
        with transaction.atomic():
            super().save(*args, **kwargs)
            # the built-in channels, in app and email, come from a data file, not from a person
            if created and (self.audit_actor or self.kind not in ("in_app", "email")):
                audit.record(
                    self.audit_actor,
                    "monitoring.channel_created",
                    self,
                    detail={"name": self.name, "kind": self.kind},
                )
