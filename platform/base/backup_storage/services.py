"""Whom a destination may serve, whether it works, and how safe the backups on it are."""

import logging
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from cryptography.fernet import InvalidToken
from django.db import connection, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from base.audit import services as audit
from base.audit.redaction import scrub_error_text
from base.backup_storage import rclone
from base.backup_storage.connection import StorageError, forwarder
from base.backup_storage.kinds import KINDS, Kind
from base.backup_storage.models import Destination
from base.backup_storage.rclone import Storage
from base.configuration.values import settings_value
from base.tenancy.models import Environment

logger = logging.getLogger(__name__)
# Plus `rclone.REMOVE_SECONDS`, name lookup included: under the 60 seconds after which the database
# ends a session that is idle in a transaction.
TEST_SECONDS = 45
UNSEEN_DAYS = "base.unchangeable_unseen_days"
TEST_LOCK = "base.backup_storage.test"
BUSY = "Another destination is being tested. Try again in a minute."
LOOK_SECONDS = 30
KEPT_LONGEST_DAYS = 95  # 3 monthly backups
ON_A_SERVER = "SHISO cannot look into a folder on a server. It is tested from that server."
NOT_PROVEN = (
    "It has no client of its own, so it takes backups only while it is proven to be unchangeable."
)
ARCHIVED = "It is archived and takes no new backups."
UNSEEN = (
    "It has no client of its own, and SHISO has not seen for {days} days that it is unchangeable."
)
Protection = Destination.Protection


def needed_lock_days() -> int:
    """The longest time a backup is kept, plus a month. The one place that says it."""
    return KEPT_LONGEST_DAYS + 30


# whom it may serve -------------------------------------------------------------------------------


def _proof_days() -> int:
    """How long a good look counts."""
    return int(settings_value(UNSEEN_DAYS))


def proven_since() -> datetime:
    """Since when a good look still counts."""
    return timezone.now() - timedelta(days=_proof_days())


def usable_by(client_id: int | None) -> QuerySet[Destination]:
    """Every destination that new backups of this client may go to, and no other; None: of every
    client. One storage login for several clients is only safe where nobody can delete a backup."""
    # The age counts here too: the daily look may not have run.
    allowed = Q(
        client=None,
        protection=Protection.UNCHANGEABLE,
        protection_seen_at__gte=proven_since(),
    )
    if client_id is not None:
        allowed |= Q(client=client_id)
    return Destination.objects.filter(allowed, active=True)


def destinations_for(environment: Environment) -> QuerySet[Destination]:
    return usable_by(environment.client_id)


def unused_because(destination: Destination) -> str:
    """Why nobody's new backups go there, in words; empty: they do."""
    if not destination.active:
        return ARCHIVED
    if destination.client_id is not None:
        return ""
    if destination.protection != Protection.UNCHANGEABLE:
        return NOT_PROVEN
    seen = destination.protection_seen_at
    return "" if seen and seen >= proven_since() else UNSEEN.format(days=_proof_days())


# whether it works --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tested:
    ok: bool
    text: str
    protection: str | None = None  # None: nothing was found out about it
    reason: str = ""


class Busy(Exception):
    """A test is running already."""


@contextmanager
def _one_at_a_time() -> Iterator[None]:
    """A test holds a web thread while a storage takes its time, so only one runs at once."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [TEST_LOCK])
        if not cursor.fetchone()[0]:
            raise Busy(BUSY)
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtext(%s))", [TEST_LOCK])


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
        kind, remote, way = _open(destination, TEST_SECONDS + rclone.REMOVE_SECONDS)
        # Every query is made by now: one that failed under the lock could not give it back.
        with _one_at_a_time(), way as port:
            return _try_out(kind, Storage(remote, port, end))
    except StorageError as error:
        return Tested(False, str(error))


def test(pk: int, actor: Any = None) -> Tested | None:
    """Write, read back, compare and remove a small file, and find out the protection. None when
    the answer does not count: somebody has changed the destination meanwhile. `Busy` while
    another test runs."""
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


def _protect(
    actor: Any, destination: Destination, protection: str, reason: str, looked: bool = True
) -> None:
    changed = destination.protection != protection
    destination.protection, destination.protection_reason = protection, reason
    if looked:  # else the date stays that of the last good look
        destination.protection_seen_at = timezone.now()
    destination.save(update_fields=["protection", "protection_reason", "protection_seen_at"])
    if changed:
        detail = {"protection": str(protection), "reason": reason}
        audit.record(actor, "destination.protection_changed", destination, detail=detail)


def lock_missing(destination: Destination, reason: str) -> None:
    """A file on it was found without its lock: it loses "Unchangeable" until a test proves it
    again. Call it inside a transaction that holds the destination's row."""
    row = Destination.objects.select_for_update().get(pk=destination.pk)
    _protect(None, row, Protection.CHANGEABLE, reason, looked=False)


def look_again() -> tuple[int, int, int]:
    """Whether every "Unchangeable" is still true, by reading only: how many were seen, lost it,
    and could not be asked. It takes the word away and never gives it: that needs a test. A storage
    that does not answer keeps it for `UNSEEN_DAYS` days, because one bad night says nothing about
    its lock."""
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
            lost += _unseen_too_long(destination, why)
            continue
        with transaction.atomic():
            if (now := _unchanged(destination, secret)) is None:
                continue
            seen += 1
            lost += bool(missing)
            _protect(None, now, Protection.CHANGEABLE if missing else now.protection, missing)
    return seen, lost, silent


def _unseen_too_long(asked: Destination, why: str) -> bool:
    """Take "Unchangeable" away when the last good look is too old. The login is not compared:
    it may be the very thing that cannot be read."""
    days = _proof_days()
    with transaction.atomic():
        now = Destination.objects.select_for_update().filter(
            pk=asked.pk,
            protection=Protection.UNCHANGEABLE,
            protection_seen_at=asked.protection_seen_at,  # no test has proven it meanwhile
            protection_seen_at__lt=proven_since(),
        )
        if (row := now.first()) is None or row.place() != asked.place():
            return False
        reason = f"SHISO could not look at it for {days} days. {why}"
        _protect(None, row, Protection.CHANGEABLE, scrub_error_text(reason)[:300], looked=False)
    return True


def _look(destination: Destination) -> str:
    end = time.monotonic() + LOOK_SECONDS
    kind, remote, way = _open(destination, LOOK_SECONDS)
    if kind.look is None:
        return "This kind has no lock."
    with way as port:
        found: str = kind.look(Storage(remote, port, end))
        return found
