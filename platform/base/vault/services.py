"""Setting, replacing, deleting and reading secrets. Every change is audited, without the value."""

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from base.audit import services as audit
from base.vault.crypto import cipher
from base.vault.models import Secret


def get(name: str) -> str:
    """The one way code reads a secret. Raises `Secret.DoesNotExist` or `InvalidToken` (a key that
    does not match)."""
    return cipher("vault").decrypt(Secret.objects.get(name=name).ciphertext.encode()).decode()


def store(
    actor: AbstractBaseUser | None, name: str, value: str, description: str | None = None
) -> Secret:
    """Set a secret, or replace its value (and its description, when given)."""
    with transaction.atomic():
        secret = Secret.objects.select_for_update().filter(name=name).first() or Secret(name=name)
        created = secret.pk is None
        secret.ciphertext = cipher("vault").encrypt(value.encode()).decode()
        if description is not None:
            secret.description = description
        secret.save()
        audit.record(
            actor, "secret.set" if created else "secret.replaced", secret, detail={"name": name}
        )
    return secret


def remove(actor: AbstractBaseUser | None, secret: Secret) -> None:
    with transaction.atomic():
        audit.record(actor, "secret.deleted", secret, detail={"name": secret.name})
        secret.delete()
