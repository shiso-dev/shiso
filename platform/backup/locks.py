"""The locks of a store on locked or shared storage: restic never sends a file again, so a copy
there is only as safe as every file of its store. SHISO lists the store and asks for the lock of
each file once; a lock that holds cannot be shortened. What a storage answers is hostile input."""

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.client import HTTPSConnection

from cryptography.fernet import InvalidToken
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from backup import restic, send
from backup.models import BackupCopy, Repository
from backup.models.copy import LOCK_AT_LEAST
from base.audit import services as audit
from base.backup_storage import connection, s3, services
from base.backup_storage.kinds import KINDS
from base.backup_storage.models import Destination
from base.backup_storage.rclone import Storage
from base.tenancy.models import Client

LOCK_SECONDS = 10 * 60  # for one store; a run that ends early goes on where it was
FIRST_SECONDS = 5 * 60  # of a run, before it looks at copies
MOST_FROM_STORAGE = 256 * 1024**2
THREADS = 8
# A file can show up after a newer one, while it is being sent: those this young are asked again.
SETTLE = timedelta(minutes=10)
NO_ANSWER = "no_lock_answer"
LOOK_OLD = "lock_look_old"  # no whole look succeeded for so long that the copy counts no more
REST = timedelta(hours=1)  # after a failed look: each one lists the store, which costs
EVERY = timedelta(hours=24)  # a store whose copies all count is looked at again
# what a look finds: every file locked, else whether only the store is closed or the destination
# loses its word too
LOCKED, STORE_ONLY, AND_DESTINATION = "", "store", "destination"
# What restic cannot do without: a list that lacks one of these proves nothing.
NEEDED = ("config", "keys/", "index/", "data/", "snapshots/")
WITHOUT_LOCK = "A file of a backup store on it has no lock that holds."
logger = logging.getLogger(__name__)


def _files(listed: list[s3.Listed], root: str) -> tuple[list[s3.Listed], bool]:
    """The versions whose locks are to be asked, and whether no file is hidden or was written over,
    which restic never does. It removes a snapshot when reading it back failed, and its own locks.
    When the answer to an upload is lost it sends the same again: versions that hold the same are
    one file, and each needs its lock."""
    found: dict[str, list[s3.Listed]] = {}
    for one in listed:
        if not (name := one.name.removeprefix(root)).startswith("locks/"):
            found.setdefault(name, []).append(one)
    if not all(any(name == n or name.startswith(n) for name in found) for n in NEEDED):
        raise connection.StorageError(s3.NO_LIST)
    files, sound = [], True
    for name, every in found.items():
        real = [one for one in every if not one.marker]
        hidden = len(real) < len(every)
        # shortcut: two equal uploads can get different ETags (some kinds of encryption); such a
        # store is closed. Comparing what they hold would mean reading both.
        same = len({(one.etag, one.size) for one in real}) == 1 and bool(real[0].etag)
        if (len(real) > 1 and not same) or (hidden and not name.startswith("snapshots/")):
            sound = False  # the others are asked all the same: one may be without a lock
        files += real  # a hidden one too: it can be shown again, and restic can find it
    return files, sound


def _sum(versions: list[s3.Listed], before: datetime | None) -> str:
    """Of the names and numbers of all versions dated before; empty without a date."""
    if before is None:
        return ""
    old = sorted(f"{one.name}\0{one.id}\n" for one in versions if one.modified < before)
    return hashlib.sha256("".join(old).encode()).hexdigest()


def _lock_of(storage: Storage, one: s3.Listed, link: HTTPSConnection) -> s3.Version:
    said = s3.lock_of_version(storage, one.name, one.id, link)
    if said is None or (one.id != "null" and said.id != one.id):
        raise connection.StorageError(s3.NO_LIST)  # not the version that was listed
    return said


def _ask_locks(
    store: Repository, storage: Storage, files: list[s3.Listed], start: datetime,
    link: Callable[[], HTTPSConnection],
) -> str:  # fmt: skip
    """Ask for the lock of each version not asked before, the oldest first, and keep how far it
    got. A date is the storage's word, and a file sent in parts carries that of its beginning:
    what appears among the old ones has all asked again."""

    through, until = store.lock_seen_through, store.locked_at_least_until
    if _sum(files, through) != store.lock_seen_sum:
        through = None
    new = [one for one in files if through is None or one.modified >= through]
    new.sort(key=lambda one: one.modified)
    # a test that failed proved nothing
    tested = store.destination.tested_at if store.destination.test_ok else None
    unlocked: datetime | None = None  # the youngest file found without a lock
    with ThreadPoolExecutor(THREADS) as pool:
        try:
            for at in range(0, len(new), THREADS):
                some = new[at : at + THREADS]
                answers = pool.map(lambda one: _lock_of(storage, one, link()), some)
                for one, said in zip(some, answers, strict=True):
                    if said.mode != "COMPLIANCE" or said.until is None:
                        unlocked = one.modified  # they come oldest first
                    elif unlocked is None:
                        until = said.until if until is None else min(until, said.until)
                        through = min(one.modified, start - SETTLE)
                # only a file sent since the last test says something about the destination
                if unlocked and (tested is None or unlocked > tested):
                    return AND_DESTINATION
        except connection.StorageError:
            if unlocked is None:
                raise
            return STORE_ONLY  # what was found stays found
        finally:  # also what was found before a run that ended early
            store.lock_seen_through, store.locked_at_least_until = through, until
            store.lock_seen_sum = _sum(files, through)
            store.save(
                update_fields=["lock_seen_through", "locked_at_least_until", "lock_seen_sum"]
            )
    return STORE_ONLY if unlocked else LOCKED


def _scan(store: Repository, start: datetime, last: float) -> str:
    """What the store's files say; `StorageError` when the storage did not say."""
    destination = store.destination
    if not (secret := destination.read_secret()):
        raise connection.StorageError("Its login is missing.")
    kind = KINDS[destination.kind]
    assert kind.remote is not None  # S3 has one
    remote = kind.remote(destination, secret)
    seconds = max(0.0, min(LOCK_SECONDS, last - time.monotonic()))
    mine, links = threading.local(), list[HTTPSConnection]()

    with connection.forwarder(
        remote.place, allow_private=destination.allow_private, seconds=seconds,
        most=MOST_FROM_STORAGE,
    ) as port:  # fmt: skip
        storage = Storage(remote, port, time.monotonic() + seconds)

        def link() -> HTTPSConnection:
            """One for each thread, kept open."""
            if not hasattr(mine, "link"):
                mine.link = s3.connection_to(storage)
                links.append(mine.link)
            made: HTTPSConnection = mine.link
            return made

        try:
            root = f"{store.path}/"
            listed = s3.versions(storage, root, link())
            files, sound = _files(listed, root)
            try:
                found = _ask_locks(store, storage, files, start, link)
            except connection.StorageError:
                if sound:
                    raise
                return STORE_ONLY  # what the list showed stays found
            return found or (LOCKED if sound else STORE_ONLY)
        finally:
            for one in links:
                one.close()


def _locked_rows(store: Repository) -> Repository:
    """The store's row, held; the destination's first, as `stores.store_for` takes it."""
    Destination.objects.select_for_update().get(pk=store.destination_id)
    return Repository.objects.select_for_update().get(pk=store.pk)


def _close(store: Repository, why: str, found: str = STORE_ONLY) -> None:
    """The store takes nothing new: later backups would stand on the same files."""
    if store.closed_why in (why, Repository.NOT_LOCKED):
        return
    store.closed_at = store.closed_at or timezone.now()
    store.closed_why = why
    store.save(update_fields=["closed_at", "closed_why"])
    environment = store.environment
    detail = {
        "environment": store.environment_id, "destination": store.destination_id,
        "number": store.number, "reason": why,
    }  # fmt: skip
    client = Client(pk=environment.client_id) if environment else None
    audit.record(None, "backup.store_closed", store, client=client, detail=detail)
    if found == AND_DESTINATION:
        services.lock_missing(store.destination, WITHOUT_LOCK)


def _say(copy: BackupCopy, why: str) -> None:
    copy.unseen_why = why
    copy.unseen_since = (copy.unseen_since or timezone.now()) if why else None
    copy.save(update_fields=["unseen_why", "unseen_since"])


@transaction.atomic
def _judge(pk: int, looked: datetime | None, found: str = LOCKED) -> None:
    """What the store's locks say of each of its copies. `looked`: the start of a whole look that
    was just made."""
    store = _locked_rows(Repository.objects.get(pk=pk))
    if found:
        _close(store, Repository.NOT_LOCKED, found)
    elif looked:
        store.locks_looked_at = looked
        store.save(update_fields=["locks_looked_at"])
    copies = BackupCopy.objects.filter(repository=store, state=BackupCopy.State.STORED)
    for copy in copies.select_for_update(of=("self",)).select_related("backup", "destination"):
        copy.repository = store
        if store.closed_why == Repository.NOT_LOCKED:
            _say(copy, Repository.NOT_LOCKED)
        elif _covered(copy, store):
            assert copy.backup.received_at and store.locked_at_least_until  # `_covered`
            if store.locked_at_least_until < copy.backup.received_at + LOCK_AT_LEAST:
                _close(store, Repository.LOCK_SHORT)
                _say(copy, Repository.LOCK_SHORT)
            else:
                if copy.unseen_why in (NO_ANSWER, LOOK_OLD):
                    _say(copy, "")
                send.use_if_counting(copy)


def _covered(copy: BackupCopy, store: Repository) -> bool:
    """Whether a whole look was begun after this copy, found by SHISO, had ended."""
    looked, ended = store.locks_looked_at, copy.checked_at
    known = copy.seen_at and copy.backup.received_at and store.locked_at_least_until
    return bool(known and looked and ended and looked >= ended)


def _waiting() -> "list[Repository]":
    """The stores with a copy that SHISO found and that has no verdict on its locks, and once a day
    those whose copies count: a file can be hidden or added later. The one whose last try is longest
    ago comes first."""
    copies = BackupCopy.objects.filter(
        BackupCopy.in_its_own_store(),
        state=BackupCopy.State.STORED,
        seen_at__isnull=False,
        destination__kind="s3",
    ).exclude(BackupCopy.needing_no_lock())
    counting = BackupCopy.objects.filter(BackupCopy.counting()).values("pk")
    waiting = copies.exclude(unseen_why__in=(Repository.NOT_LOCKED, Repository.LOCK_SHORT)).exclude(
        pk__in=counting
    )
    daily = copies.filter(pk__in=counting, repository__locks_looked_at__lte=timezone.now() - EVERY)
    stores = Repository.objects.filter(
        Q(pk__in=waiting.values("repository")) | Q(pk__in=daily.values("repository"))
    )
    stores = stores.exclude(locks_failed_at__gt=timezone.now() - REST)
    order = F("locks_tried_at").asc(nulls_first=True)
    return list(stores.select_related("destination").order_by(order, "pk"))


def _look(store: Repository, last: float) -> bool:
    """False when nothing more is to be asked of the destination in this run."""
    start = timezone.now()
    Repository.objects.filter(pk=store.pk).update(locks_tried_at=start)
    seen = BackupCopy.objects.filter(
        repository=store, state=BackupCopy.State.STORED, seen_at__isnull=False
    )
    old = store.locks_looked_at
    fresh = old and old > start - EVERY
    if store.closed_why == Repository.NOT_LOCKED or (
        fresh and not seen.filter(checked_at__gt=old).exists()
    ):
        _judge(store.pk, None)  # the look that was made says enough
        return True
    try:
        found = _scan(store, start, last)
    except (connection.StorageError, InvalidToken) as error:
        why = str(error) or "its login cannot be read"
        logger.warning("The locks of store %s could not be looked at: %s", store.pk, why)
        # a word of the list or of a verdict stays
        waiting = seen.exclude(pk__in=BackupCopy.objects.filter(BackupCopy.counting())).filter(
            unseen_why__in=("", NO_ANSWER)
        )
        waiting.filter(unseen_since=None).update(unseen_since=timezone.now())
        waiting.update(unseen_why=NO_ANSWER)
        Repository.objects.filter(pk=store.pk).update(locks_failed_at=timezone.now())
        return False
    _judge(store.pk, start, found)
    return True


def _say_old() -> None:
    """Say on the copies of each store whose last whole look no longer counts why they do not. A
    word of the list or of a verdict stays."""
    old = BackupCopy.objects.filter(
        state=BackupCopy.State.STORED,
        seen_at__isnull=False,
        repository__locks_looked_at__isnull=False,
        unseen_why__in=("", NO_ANSWER),
    ).exclude(BackupCopy.needing_no_lock())
    old = old.exclude(repository__in=Repository.looked_lately())
    old.filter(unseen_since=None).update(unseen_since=timezone.now())
    old.update(unseen_why=LOOK_OLD)


def look_at_locks(away: set[int], end: float, last: float | None = None) -> list[str]:
    """One look at each store that waits, none begun after `end` and none at a destination in
    `away`. A look ends at the latest at `last`, or else when the last look at a copy may, so the
    run stays within its job's time. Returns the stores whose look broke."""
    last = end + restic.LOOK_SECONDS if last is None else last
    broken = []
    for store in _waiting():
        if time.monotonic() >= end:
            break
        if store.destination_id in away:
            continue
        try:
            if not _look(store, last):
                away.add(store.destination_id)
        except Exception:  # one store never stops the others
            logger.exception("store %s could not be looked at", store.pk)
            broken.append(f"store {store.pk}")
    _say_old()
    return broken
