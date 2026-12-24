"""Whom a destination may serve, whether it works, and how safe the backups on it are."""

import logging
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from cryptography.fernet import InvalidToken
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from base.audit import services as audit
from base.backup_storage.connection import StorageError, forwarder
from base.backup_storage.kinds import KINDS, Kind
from base.backup_storage.models import Destination
from base.backup_storage.rclone import Storage
from base.tenancy.models import Environment

logger = logging.getLogger(__name__)
TEST_SECONDS = 45  # the whole test, under the 60 seconds after which the web server ends a request
LOOK_SECONDS = 30
KEPT_LONGEST_DAYS = 95  # 3 monthly backups
ON_A_SERVER = "SHISO cannot look into a folder on a server. It is tested from that server."
NOT_PROVEN = (
    "It has no client of its own, so it takes backups only while it is proven to be unchangeable."
)
ARCHIVED = "It is archived and takes no new backups."
Protection = Destination.Protection


def needed_lock_days() -> int:
    """The longest time a backup is kept, plus a month. The one place that says it."""
    return KEPT_LONGEST_DAYS + 30


# whom it may serve -------------------------------------------------------------------------------


def usable_by(client_id: int | None) -> QuerySet[Destination]:
    """Every destination that new backups of this client may go to, and no other; None: of every
    client. One storage login for several clients is only safe where nobody can delete a backup."""
    allowed = Q(client=None, protection=Protection.UNCHANGEABLE)
    if client_id is not None:
        allowed |= Q(client=client_id)
    return Destination.objects.filter(allowed, active=True)


def destinations_for(environment: Environment) -> QuerySet[Destination]:
    return usable_by(environment.client_id)


def unused_because(destination: Destination) -> str:
    """Why nobody's new backups go there, in words; empty: they do."""
    if not destination.active:
        return ARCHIVED
    shared = destination.client_id is None
    return NOT_PROVEN if shared and destination.protection != Protection.UNCHANGEABLE else ""


# whether it works --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tested:
    ok: bool
    text: str
    protection: str | None = None  # None: nothing was found out about it
    reason: str = ""


def _open(destination: Destination, seconds: float) -> Any:
    """The storage behind the destination, for at most `seconds`."""
    kind = KINDS.get(destination.kind)
    if kind is None:
        raise StorageError("The module that brings this kind of storage is not installed.")
    if kind.remote is None:
        raise StorageError(ON_A_SERVER)
    remote = kind.remote(destination, destination.read_secret())
    way = forwarder(remote.place, allow_private=destination.allow_private, seconds=seconds)
    return kind, remote, way


def _try_out(kind: Kind, storage: Storage) -> Tested:
    name, data = f"shiso-test-{secrets.token_hex(8)}", secrets.token_hex(32).encode()
    try:
        storage.write(name, data)  # it can arrive although the storage's answer does not
        if storage.read(name, len(data) + 1) != data:
            raise StorageError("The storage gave back something else than it was given.")
        missing, until = kind.prove(storage, name) if kind.prove else ("This kind has no lock.", "")
    except Exception:
        with suppress(StorageError):  # the first reason is the one to show
            storage.remove(name)
        raise
    storage.remove(name)
    if storage.read(name, 1) is not None:
        raise StorageError("The storage did not remove the test file.")
    text = "Works."
    if until:
        text += f" The bucket's lock keeps the small test file until {until}."
    protection = Protection.CHANGEABLE if missing else Protection.UNCHANGEABLE
    return Tested(True, text, protection, missing)


def _ask(destination: Destination) -> Tested:
    end = time.monotonic() + TEST_SECONDS
    try:
        kind, remote, way = _open(destination, TEST_SECONDS)
        with way as port:
            return _try_out(kind, Storage(remote, port, end))
    except StorageError as error:
        return Tested(False, str(error))


def test(pk: int, actor: Any = None) -> Tested | None:
    """Write, read back, compare and remove a small file, and find out the protection. None when
    the answer does not count: somebody has changed the destination meanwhile."""
    destination = Destination.objects.get(pk=pk)
    secret = destination.read_secret()
    found = _ask(destination)
    with transaction.atomic():
        now = _unchanged(destination, secret)
        if now is None:
            return None
        now.tested_at, now.test_ok, now.test_result = timezone.now(), found.ok, found.text
        now.save(update_fields=["tested_at", "test_ok", "test_result"])
        audit.record(actor, "destination.tested", now, detail={"ok": found.ok})
        if found.protection is not None:
            _protect(actor, now, found.protection, found.reason)
    return found


def _unchanged(asked: Destination, secret: str) -> Destination | None:
    """The locked row, while it is still what was asked."""
    now = Destination.objects.select_for_update().filter(pk=asked.pk).first()
    same = now is not None and now.place() == asked.place() and now.read_secret() == secret
    return now if same else None


def _protect(actor: Any, destination: Destination, protection: str, reason: str) -> None:
    changed = destination.protection != protection
    destination.protection, destination.protection_reason = protection, reason
    destination.protection_seen_at = timezone.now()
    destination.save(update_fields=["protection", "protection_reason", "protection_seen_at"])
    if changed:
        detail = {"protection": str(protection), "reason": reason}
        audit.record(actor, "destination.protection_changed", destination, detail=detail)


def look_again() -> tuple[int, int, int]:
    """Whether every "Unchangeable" is still true, by reading only: how many were seen, lost it,
    and could not be asked. It takes the word away and never gives it: that needs a test. A storage
    that does not answer keeps it, because silence says nothing about its lock."""
    seen = lost = silent = 0
    # In any order: a run that is stopped at its limit does not leave out the same ones every day.
    rows = Destination.objects.filter(protection=Protection.UNCHANGEABLE)
    for destination in rows.order_by("?"):
        try:
            secret = destination.read_secret()
            missing = _look(destination)
        except (StorageError, InvalidToken) as error:
            silent += 1
            why = str(error) or "its login cannot be read"
            logger.warning("Destination %s could not be looked at: %s", destination.pk, why)
            continue
        with transaction.atomic():
            if (now := _unchanged(destination, secret)) is None:
                continue
            seen += 1
            lost += bool(missing)
            _protect(None, now, Protection.CHANGEABLE if missing else now.protection, missing)
    return seen, lost, silent


def _look(destination: Destination) -> str:
    end = time.monotonic() + LOOK_SECONDS
    kind, remote, way = _open(destination, LOOK_SECONDS)
    if kind.look is None:
        return "This kind has no lock."
    with way as port:
        found: str = kind.look(Storage(remote, port, end))
        return found
