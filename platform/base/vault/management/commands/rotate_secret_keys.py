"""Re-encrypt everything SHISO encrypts, each with the first key of its purpose: vault secrets,
stored Idempotency-Key responses, and the phone-app (TOTP) secrets and recovery-code seeds. Put the
new key first in `SHISO_VAULT_KEYS` / `SHISO_IDEMPOTENCY_KEYS` / `SHISO_MFA_ENCRYPTION_KEY`, restart
every SHISO process with the new ring (a worker still on the old ring can write under the old key
after the run), run this, then drop the old key: after that the old key decrypts nothing."""

from typing import Any

from allauth.mfa.models import Authenticator
from cryptography.fernet import InvalidToken
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from base.accounts.models import IdempotencyRecord
from base.vault.crypto import cipher
from base.vault.models import Secret

# Authenticator.data fields holding ciphertext (a list for migrated recovery codes).
MFA_FIELDS = ("secret", "seed", "migrated_codes")


def _rotate(purpose: str, token: str, where: str) -> str:
    try:
        return cipher(purpose).rotate(token.encode()).decode()
    except InvalidToken:
        raise CommandError(
            f"{where}: no key of the {purpose} ring decrypts it; nothing was changed"
        ) from None


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args: Any, **options: Any) -> None:
        with transaction.atomic():
            stores: list[tuple[str, Any, str]] = [
                ("vault", Secret, "ciphertext"),
                ("idempotency", IdempotencyRecord, "payload"),
            ]
            for purpose, model, column in stores:
                rows = list(model.objects.exclude(**{column: ""}).select_for_update())
                for row in rows:
                    setattr(
                        row,
                        column,
                        _rotate(purpose, getattr(row, column), f"{model.__name__} {row.pk}"),
                    )
                model.objects.bulk_update(rows, [column])
                self.stdout.write(f"{purpose}: {len(rows)} re-encrypted")
            authenticators = list(Authenticator.objects.select_for_update())
            for authenticator in authenticators:
                where = f"Authenticator {authenticator.pk}"
                for field in MFA_FIELDS:
                    value = authenticator.data.get(field)
                    if isinstance(value, list):
                        authenticator.data[field] = [_rotate("mfa", v, where) for v in value]
                    elif value is not None:
                        authenticator.data[field] = _rotate("mfa", value, where)
            Authenticator.objects.bulk_update(authenticators, ["data"])
            self.stdout.write(f"mfa: {len(authenticators)} re-encrypted")
