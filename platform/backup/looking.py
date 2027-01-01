"""SHISO's own look: it opens the store of a copy that a server called stored, finds the snapshot
and compares the manifest in it with the backup's. Only what it saw counts; when it could not look,
nothing changes but that it says since when. What it saw once it lists every night (`night`)."""

import hashlib
import json
import logging
import time
from datetime import timedelta
from typing import Any

from django.core.management import CommandError
from django.db import transaction
from django.db.models import F, QuerySet
from django.utils import timezone

from backup import locks, restic, send
from backup.models import BackupCopy, Repository
from base.vault import services as vault

MOST_PATH = 4096
RUN_SECONDS = 20 * 60  # a run begins no look after this; read at each use
logger = logging.getLogger(__name__)


def _unseen() -> QuerySet[BackupCopy]:
    """What is to be looked for."""
    return BackupCopy.objects.filter(
        BackupCopy.in_its_own_store(),
        state=BackupCopy.State.STORED,
        seen_at=None,
        destination__kind="s3",
        backup__environment__isnull=False,
    )


def _still(looked: BackupCopy) -> QuerySet[BackupCopy]:
    """The copy, while it is what was looked for."""
    return BackupCopy.objects.filter(
        pk=looked.pk, state=looked.state, seen_at=looked.seen_at, snapshot=looked.snapshot,
        operation=looked.operation_id, repository=looked.repository_id,
    )  # fmt: skip


def _folder(listed: Any, copy: BackupCopy) -> str | None:
    """Where in the copy's snapshot the backup lies; None when the store does not hold it."""
    for one in listed or []:
        if (
            one["id"] == copy.snapshot
            # of a deleted environment its number is gone; the store is its own
            and (
                copy.backup.environment_id is None
                or one["hostname"] == f"e{copy.backup.environment_id}"
            )
            and copy.backup.name in (one.get("tags") or [])
        ):
            path = one["paths"][0]
            # the server wrote it: it becomes an argument of restic
            sound = path.startswith("/") and path.isprintable() and len(path) < MOST_PATH
            if sound and ".." not in path.split("/"):
                return str(path)
    return None


def _held(copy: BackupCopy) -> bool:
    """Whether the store holds the backup as it was made."""
    store = copy.repository
    assert store is not None  # `in_its_own_store`
    password = vault.get(store.secret_name)
    with restic.opened(copy.destination, password, store.path) as opened:
        listed, manifest = bytearray(), hashlib.sha256()
        try:
            tag = f"--tag={copy.backup.name}"
            opened.read("snapshots", "--json", tag, most=restic.MOST_LIST, take=listed.extend)
        except restic.NoStoreThere:
            return False
        try:
            folder = _folder(json.loads(listed), copy)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
            raise restic.CouldNotLook("unreachable", reached=True) from None
        if folder is None:
            return False
        try:
            opened.read(
                "dump", copy.snapshot, f"{folder}/manifest.json", most=restic.MOST_MANIFEST,
                take=manifest.update,
            )  # fmt: skip
        except restic.NoStoreThere:
            raise restic.CouldNotLook("unreachable", reached=True) from None
        except restic.CouldNotLook as error:
            raise restic.CouldNotLook(error.why, reached=True, slow=error.slow) from None
    return manifest.hexdigest() == copy.backup.manifest_sha256


@transaction.atomic
def _found(looked: BackupCopy, there: bool) -> None:
    if (copy := _still(looked).select_for_update(of=("self",)).first()) is None:
        return
    copy.unseen_since, copy.unseen_why = None, ""
    copy.seen_at = timezone.now() if there else None
    copy.save(update_fields=["seen_at", "unseen_since", "unseen_why"])
    if there:
        # the store answered: what said it was gone begins anew
        Repository.objects.filter(pk__in=[copy.repository_id]).update(no_store_since=None)
        send.use_if_counting(copy)
    else:
        send.not_in_storage(copy)


def ends_destination(error: restic.CouldNotLook) -> bool:
    """Whether nothing more is to be asked of the destination in this run."""
    refused = not error.reached and error.why in ("unreachable", "login")
    return refused or error.slow or error.why == "too_much"


def put_behind(model: type[BackupCopy] | type[Repository], rows: list[Any]) -> None:
    """Rows of a destination that is left out, those not tried first. They must not come first again
    in the next run. They keep their order and the bad one goes last, or it would hold them up in
    every run."""
    now = timezone.now()
    for place, one in enumerate(rows):
        one.look_tried_at = now + timedelta(microseconds=place)
    model._default_manager.bulk_update(rows, ["look_tried_at"], batch_size=500)


def _look(copy: BackupCopy) -> bool:
    """False when nothing more is to be asked of the destination in this run."""
    BackupCopy.objects.filter(pk=copy.pk).update(look_tried_at=timezone.now())
    try:
        there = _held(copy)
    except restic.CouldNotLook as error:
        _still(copy).filter(unseen_since=None).update(unseen_since=timezone.now())
        _still(copy).update(unseen_why=error.why)
        return not ends_destination(error)
    _found(copy, there)
    return True


def look_at_copies() -> int:
    """One look at each copy not seen yet, the one whose last try is longest ago first; then the
    lists of the stores that are due (`night`) and a look at the locks of the stores that need it.
    Returns how many copies; after all, raises when one broke."""
    from backup import night  # it imports this module

    start = time.monotonic()
    end = start + RUN_SECONDS
    half = start + RUN_SECONDS / 2  # the rest is for the lists, however slow these looks are
    looked, away = 0, set[int]()
    # The stores that waited since the last run first: the copies below may use up their time. These
    # looks end early enough to leave the copies some of theirs, and the lists all of theirs.
    first = start + min(RUN_SECONDS, locks.FIRST_SECONDS)
    no_locks = set[int]()  # a store that cannot be read says nothing about the copies beside it
    # each of these begins with at least half of the share left
    broken = locks.look_at_locks(no_locks, (start + first) / 2, first)
    waiting = _unseen().order_by(F("look_tried_at").asc(nulls_first=True), "pk")
    rows = list(waiting.select_related("backup", "destination", "repository"))
    for at, copy in enumerate(rows, 1):
        if time.monotonic() >= half:
            break
        if copy.destination_id in away:
            continue
        try:
            if not _look(copy):
                away.add(copy.destination_id)
                behind = [one for one in rows[at:] if one.destination_id == copy.destination_id]
                put_behind(BackupCopy, [*behind, copy])
            looked += 1
        except Exception:  # one copy never stops the others
            logger.exception("copy %s could not be looked at", copy.pk)
            broken.append(f"copy {copy.pk}")
    broken += night.list_stores(end)
    broken += locks.look_at_locks(no_locks, end)
    if broken:
        raise CommandError(f"not looked at, because of an error: {', '.join(broken)}")
    return looked
