"""The recovery key opens every backup. Only the process of a job with the role `backup` holds it
(`base/runner/roles.py`); everything else knows the fingerprints. A store's password is calculated
from the key and the store's path.

What `store_path` and `password` make may never change: backups that exist are opened with it, by
hand too, with `openssl kdf` and nothing but the recovery kit and the path."""

from collections.abc import Callable, Iterable
from typing import Any

from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from base.audit import services as audit
from base.backup_storage.models import Destination, RecoveryKey
from base.tenancy.models import PartnerInstallation
from base.vault.crypto import fingerprint

STORE = "shiso-store-v1:"  # backups of an environment
ARCHIVE = "shiso-archive-v1:"  # SHISO's own
ALWAYS = "all"  # the period of a store that is not begun anew each month


class NoRecoveryKey(Exception):
    """This process does not hold the key with that fingerprint."""


def store_path(
    destination: Destination, environment_id: int, key: str, period: str, number: int = 1
) -> str:
    """The part that the password belongs to; `in_folder` puts the destination's folder in front.
    Keep the finished path with the store: the installation's id is made anew with its row."""
    installation = PartnerInstallation.objects.values_list("pk", flat=True).get()
    path = f"shiso-{installation}/{destination.code}/e{environment_id}/{key}/{period}"
    return path if number == 1 else f"{path}-{number}"  # the ones before it are closed


def in_folder(destination: Destination, path: str) -> str:
    folder = destination.folder.rstrip("/")
    return f"{folder}/{path}" if folder else path


def password(key: str, purpose: str, path: str) -> str:
    """HKDF-SHA-256, 32 bytes, no salt, as 64 hexadecimal characters."""
    made = HKDF(algorithm=SHA256(), length=32, salt=None, info=f"{purpose}{path}".encode())
    return made.derive(key.encode()).hex()


def recovery_key(wanted: str) -> str:
    """The key with this fingerprint, in a process that holds it."""
    for key in settings.SHISO_RECOVERY_KEYS:
        if fingerprint("recovery", key) == wanted:
            return str(key)
    raise NoRecoveryKey(f"This process does not hold the recovery key {wanted}.")


def write_fingerprints() -> None:
    """Note which keys there are and their order. For a job with the role `backup`. A key that
    kept backups need is not taken out of the list."""
    known = [fingerprint("recovery", key) for key in settings.SHISO_RECOVERY_KEYS]
    if not known:
        raise NoRecoveryKey("This process holds no recovery key.")
    if gone := sorted(still_needed() - set(known)):
        raise NoRecoveryKey(
            "Kept backups were made with a recovery key that is no longer in SHISO_RECOVERY_KEY: "
            f"{', '.join(gone)}. Put it back behind the newest one."
        )
    with transaction.atomic():
        RecoveryKey.objects.exclude(fingerprint__in=known).update(position=None)
        for position, one in enumerate(known):
            RecoveryKey.objects.update_or_create(fingerprint=one, defaults={"position": position})


def confirm(key: RecoveryKey, actor: Any) -> None:
    """The person has shown that the recovery kit with this key is kept. Whoever calls this has
    checked the kit's number and who the person is."""
    key.confirmed_by, key.confirmed_at = actor, timezone.now()
    with transaction.atomic():
        key.save(update_fields=["confirmed_by", "confirmed_at"])
        audit.record(actor, "recoverykey.confirmed", key, detail={"fingerprint": key.fingerprint})


def key_for_new_store() -> RecoveryKey | None:
    """The newest confirmed key; the newest one while none was ever confirmed. None: a new store
    has to wait."""
    held = RecoveryKey.objects.filter(position__isnull=False).order_by("position")
    if RecoveryKey.objects.filter(confirmed_at__isnull=False).exists():
        held = held.filter(confirmed_at__isnull=False)
    return held.first()


# Which keys must stay in the list ----------------------------------------------------------------

_NEEDS: list[Callable[[], Iterable[str]]] = []


def register_need(needed: Callable[[], Iterable[str]]) -> None:
    """`needed()` gives the fingerprints of the keys that the module's kept backups were made
    with. From its `AppConfig.ready`."""
    if needed not in _NEEDS:
        _NEEDS.append(needed)


def still_needed() -> set[str]:
    return {one for needed in _NEEDS for one in needed()}
