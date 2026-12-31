"""Once a day each store with copies that SHISO saw is listed and compared with them. A copy is
missing only after a complete list that lacks its snapshot; a list that failed changes no state.
Several stores are asked at once; only the calling thread writes the database."""

import json
import logging
import re
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import connections, transaction
from django.db.models import F, Min, Q, QuerySet
from django.utils import timezone

from backup import looking, restic, send, services
from backup.models import BackupCopy, Repository
from base.vault import services as vault

EVERY = timedelta(hours=24)  # after the last complete list
AT_ONCE = 4
SNAPSHOT_ID = re.compile(r"[0-9a-f]{64}")
S = BackupCopy.State
logger = logging.getLogger(__name__)


def _listable() -> QuerySet[BackupCopy]:
    """The copies that a list of their store is compared with: those that SHISO saw once."""
    seen = Q(state=S.STORED, seen_at__isnull=False) | Q(state=S.MISSING)
    return looking.own_copies().filter(seen)


def _due() -> list[Repository]:
    """The stores to list, the one whose last try is longest ago first: one that failed comes after
    all that wait since yesterday."""
    # without a list yet, a store counts from when the first of its copies was seen
    since = dict(_listable().values_list("repository").annotate(Min("seen_at")))
    stores = Repository.objects.filter(pk__in=since).select_related("destination")
    order = (F("look_tried_at").asc(nulls_first=True), F("looked_at").asc(nulls_first=True), "pk")
    before = timezone.now() - EVERY
    return [
        s for s in stores.order_by(*order) if (at := s.looked_at or since[s.pk]) and at <= before
    ]


def _copies(store: Repository) -> list[BackupCopy]:
    """What the list is compared with: read before it is asked for, so a copy that arrives while it
    runs is not missed in it."""
    rows = _listable().filter(repository=store)
    return list(rows.select_related("backup", "destination", "repository"))


def _snapshots(listed: bytes | bytearray) -> set[str]:
    """The snapshot numbers of a list. The storage wrote it: one that is not wholly as restic writes
    it is no list."""
    try:
        found = json.loads(listed)
        found = [] if found is None else found  # an empty store, as some versions say it
        assert isinstance(found, list)
        numbers = [one["id"] for one in found]
        assert all(SNAPSHOT_ID.fullmatch(number) for number in numbers)
    except (AssertionError, ValueError, KeyError, TypeError, RecursionError):
        raise restic.CouldNotLook("unreachable", reached=True) from None
    return set(numbers)


def _listed(store: Repository, password: str) -> set[str]:
    """Runs in a thread of its own and writes nothing."""
    listed = bytearray()
    try:
        with restic.opened(store.destination, password, store.path) as opened:
            try:
                opened.read("snapshots", "--json", most=restic.MOST_LIST, take=listed.extend)
            except restic.NoStoreThere:
                return set()  # it had backups, and is gone
        return _snapshots(listed)
    finally:
        connections.close_all()  # this thread's own, for the destination's secret


@transaction.atomic
def _gone(looked: BackupCopy) -> None:
    rows = looking._still(looked).select_for_update(of=("self",))
    if (copy := rows.first()) is None:
        return
    copy.state, copy.unseen_since, copy.unseen_why = S.MISSING, None, ""
    copy.save(update_fields=["state", "unseen_since", "unseen_why"])
    services.say(copy.backup, "backup.copy_missing", copy.destination, snapshot=copy.snapshot)
    services.left_without(copy)


@transaction.atomic
def _back(looked: BackupCopy) -> None:
    rows = looking._still(looked).select_for_update(of=("self",))
    if (copy := rows.first()) is None:
        return
    copy.state, copy.seen_at = S.STORED, timezone.now()
    copy.unseen_since, copy.unseen_why = None, ""
    copy.save(update_fields=["state", "seen_at", "unseen_since", "unseen_why"])
    services.say(copy.backup, "backup.copy_found_again", copy.destination)
    send.kept_again(copy)


def _not_seen(copies: list[BackupCopy], why: str) -> None:
    rows = BackupCopy.objects.filter(pk__in=[one.pk for one in copies])
    rows.filter(unseen_since=None).update(unseen_since=timezone.now())
    rows.update(unseen_why=why)


def _look_again(copy: BackupCopy) -> None:
    """A missing copy that is listed again counts only after a whole look, as a new one."""
    try:
        there = looking._held(copy)
    except restic.CouldNotLook as error:
        _not_seen([copy], error.why)
        return
    if there:
        _back(copy)


def _compare(store: Repository, copies: list[BackupCopy], found: set[str], end: float) -> None:
    seen = BackupCopy.objects.filter(pk__in=[one.pk for one in copies])
    seen.exclude(unseen_since=None).update(unseen_since=None, unseen_why="")
    complete = True
    for copy in copies:
        if copy.state == S.STORED and copy.snapshot not in found:
            _gone(copy)
        elif copy.state == S.MISSING and copy.snapshot in found:
            if time.monotonic() < end:
                _look_again(copy)
            else:
                complete = False  # the store stays due
    known = BackupCopy.objects.filter(repository=store).values_list("snapshot", flat=True)
    values: dict[str, object] = {"unknown_snapshots": len(found - set(known))}
    if complete:
        values["looked_at"] = timezone.now()
    Repository.objects.filter(pk=store.pk).update(**values)


@dataclass
class _Run:
    end: float
    waiting: deque[Repository]
    running: dict[Future[set[str]], tuple[Repository, list[BackupCopy]]] = field(
        default_factory=dict
    )
    # by destination: those not asked any more, then those that did not answer
    skipped: dict[int, list[Repository]] = field(default_factory=dict)
    failed: dict[int, list[Repository]] = field(default_factory=dict)
    broken: list[str] = field(default_factory=list)

    def fill(self, pool: ThreadPoolExecutor) -> None:
        while self.waiting and len(self.running) < AT_ONCE and time.monotonic() < self.end:
            store = self.waiting.popleft()
            if store.destination_id in self.failed:
                self.skipped.setdefault(store.destination_id, []).append(store)
                continue
            try:
                copies = _copies(store)
                password = vault.get(store.secret_name)
                Repository.objects.filter(pk=store.pk).update(look_tried_at=timezone.now())
                self.running[pool.submit(_listed, store, password)] = (store, copies)
            except Exception:  # one store never stops the others
                self.log(store)

    def take(self, done: Future[set[str]]) -> None:
        store, copies = self.running.pop(done)
        try:
            try:
                found = done.result()
            except restic.CouldNotLook as error:
                _not_seen(copies, error.why)
                if looking.ends_destination(error):
                    self.failed.setdefault(store.destination_id, []).append(store)
            else:
                _compare(store, copies, found, self.end)
        except Exception:
            self.log(store)

    def log(self, store: Repository) -> None:
        logger.exception("store %s could not be listed", store.pk)
        self.broken.append(f"store {store.pk}")


def list_stores(end: float) -> list[str]:
    """List what is due until `end`; the stores that broke."""
    run = _Run(end, deque(_due()))
    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        run.fill(pool)
        while run.running:
            for done in wait(run.running, return_when=FIRST_COMPLETED).done:
                run.take(done)
            run.fill(pool)
    for destination, failed in run.failed.items():
        untried = [s for s in run.waiting if s.destination_id == destination]
        looking.put_behind(Repository, [*run.skipped.get(destination, []), *untried, *failed])
    return run.broken
