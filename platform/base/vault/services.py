"""Setting, replacing, deleting and reading secrets. Every change is audited, without the value."""

from cryptography.fernet import InvalidToken
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from base.audit import services as audit
from base.vault.crypto import seal, unseal
from base.vault.models import Secret

# The names of the keys SHISO makes for itself start with this, then the module and the use. The
# record rule `vault_secret_rule_reserved` hides them, and the pattern of a name that a person
# types has no colon, so the Secrets screen cannot show, replace or delete one.
RESERVED = "shiso:"


def get(name: str) -> str:
    """The one way code reads a secret. Raises `Secret.DoesNotExist` or `InvalidToken` (a key that
    does not match, or a text that was encrypted for another name)."""
    value = unseal(name, Secret.objects.get(name=name).ciphertext)
    if value is None:
        raise InvalidToken(f"What is stored as {name} was not encrypted for this name")
    return value


def store(
    actor: AbstractBaseUser | None, name: str, value: str, description: str | None = None
) -> Secret:
    """Set a secret, or replace its value (and its description, when given)."""
    with transaction.atomic():
        secret = Secret.objects.select_for_update().filter(name=name).first() or Secret(name=name)
        created = secret.pk is None
        secret.ciphertext = seal(name, value)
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
