"""Re-encrypt everything SHISO encrypts, each with the first key of its purpose: vault secrets,
stored Idempotency-Key responses, and the phone-app (TOTP) secrets and recovery-code seeds. Put the
new key first in `SHISO_VAULT_KEYS` / `SHISO_IDEMPOTENCY_KEYS` / `SHISO_MFA_ENCRYPTION_KEY`, restart
every SHISO process with the new ring (a worker still on the old ring can write under the old key
after the run), run this, then drop the old key: after that the old key decrypts nothing.
With `--check` it changes nothing and says how many rows each key opens, and which secret does not
belong to its name."""

from collections.abc import Iterator
from typing import Any

from allauth.mfa.models import Authenticator
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection, transaction

from base.accounts.models import IdempotencyRecord
from base.vault.crypto import cipher, fingerprint, unseal
from base.vault.models import Secret

STORES: list[tuple[str, Any, str]] = [
    ("vault", Secret, "ciphertext"),
    ("idempotency", IdempotencyRecord, "payload"),
]
# Authenticator.data fields holding ciphertext (a list for migrated recovery codes).
MFA_FIELDS = ("secret", "seed", "migrated_codes")


def _rotate(purpose: str, token: str, where: str) -> str:
    if not token:
        return token
    try:
        return cipher(purpose).rotate(token.encode()).decode()
    except InvalidToken:
        raise CommandError(
            f"{where}: no key of the {purpose} ring decrypts it; nothing was changed"
        ) from None


def _opened_by(ring: list[Fernet], value: Any) -> int:
    """The place in the ring of the key that opens the value; `len(ring)` when none does."""
    if isinstance(value, str):
        for place, key in enumerate(ring):
            try:
                key.decrypt(value.encode())
            except InvalidToken:
                continue
            return place
    return len(ring)


def _stored_values() -> Iterator[tuple[str, str, Iterator[tuple[int, list[Any]]]]]:
    """Per purpose the model's name and, for each row, its number and what it holds encrypted."""
    for purpose, model, column in STORES:
        rows = model.objects.order_by("pk").values_list("pk", column)
        yield purpose, model.__name__, ((pk, [value]) for pk, value in rows.iterator())
    methods = Authenticator.objects.order_by("pk").values_list("pk", "data")
    yield "mfa", "Authenticator", ((pk, _mfa_values(data)) for pk, data in methods.iterator())


def _mfa_values(data: dict[str, Any]) -> list[Any]:
    fields = [data.get(field) for field in MFA_FIELDS]
    return [v for field in fields for v in (field if isinstance(field, list) else [field])]


def _of_another_name() -> Iterator[str]:
    """The secrets a key opens and SHISO still refuses to read: copied from another row, or written
    before a secret carried its name."""
    for secret in Secret.objects.order_by("pk").iterator():
        try:
            if unseal(secret.name, secret.ciphertext) is None:
                yield f"{secret.pk} ({secret.name})"
        except InvalidToken:
            continue  # no key opens it, which the check says already


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--check",
            action="store_true",
            help="Change nothing: count the rows each key opens and list those SHISO cannot read.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["check"]:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                self.report_keys()
        else:
            self.rotate()

    def report_keys(self) -> None:
        lost = 0
        # SHISO's own secrets are on no screen: the number alone would not say which one
        names = dict(Secret.objects.values_list("pk", "name"))
        for purpose, model, rows in _stored_values():
            keys = settings.SHISO_KEYS[purpose]
            ring = [Fernet(key) for key in keys]
            first = older = 0
            unopened: list[str] = []
            for pk, values in rows:
                # An empty response is a request that still runs; reading an empty secret fails.
                places = [_opened_by(ring, v) for v in values if v or purpose == "vault"]
                worst = max(places, default=None)  # one value nobody can open spoils the row
                if worst == len(ring):
                    unopened.append(f"{pk} ({names[pk]})" if model == "Secret" else str(pk))
                elif worst == 0:
                    first += 1
                elif worst is not None:
                    older += 1
            self.stdout.write(
                f"{purpose}: {first + older + len(unopened)} rows, {first} opened by the first "
                f"key, {older} by an older key, {len(unopened)} by no key"
            )
            for number, key in enumerate(keys, 1):
                self.stdout.write(f"  key {number}: {fingerprint(purpose, key)}")
            if unopened:
                self.stdout.write(f"  no key opens {model} {', '.join(unopened)}")
            lost += len(unopened)
        if foreign := list(_of_another_name()):
            self.stdout.write(f"not encrypted for this name: Secret {', '.join(foreign)}")
        lost += len(foreign)
        if lost:
            raise CommandError(f"{lost} rows cannot be read; nothing was changed")

    def rotate(self) -> None:
        with transaction.atomic():
            for purpose, model, column in STORES:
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
