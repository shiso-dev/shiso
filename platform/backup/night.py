"""Once a day each store with copies that SHISO saw is listed and compared with them. A copy is
missing only after a complete list that lacks its snapshot, or after two answers, an hour apart,
that there is no store; a list that failed changes no state. Several stores are listed at once and
one whole look runs beside them; only the calling thread writes the database."""

import json
import logging
import re
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from django.db import connections, transaction
from django.db.models import F, Min, Q, QuerySet
from django.utils import timezone

from backup import locks, looking, restic, send, services
from backup.models import BackupCopy, Repository
from base.vault import services as vault

EVERY = timedelta(hours=24)  # after the last complete list
ASK_AGAIN = timedelta(hours=1)  # the least between the two answers that say a store is gone
AT_ONCE = 4
SNAPSHOT_ID = re.compile(r"[0-9a-f]{64}")
S = BackupCopy.State
# what the look at the locks says of a copy; a list neither writes over a verdict nor clears any
VERDICTS = (Repository.NOT_LOCKED, Repository.LOCK_SHORT)
LOCK_WORDS = (*VERDICTS, locks.NO_ANSWER, locks.LOOK_OLD)
logger = logging.getLogger(__name__)


def _listable() -> QuerySet[BackupCopy]:
    """The copies that a list of their store is compared with: those that SHISO saw once."""
    seen = Q(state=S.STORED, seen_at__isnull=False) | Q(state=S.MISSING)
    own = BackupCopy.in_its_own_store()
    return BackupCopy.objects.filter(own, seen, destination__kind="s3")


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
    # those looked at again take turns, when a night has no time for all
    order = (F("look_tried_at").asc(nulls_first=True), "pk")
    return list(rows.select_related("backup", "destination", "repository").order_by(*order))


def _snapshots(listed: bytes | bytearray) -> set[str]:
    """The snapshot numbers of a list. The storage wrote it: one that is not wholly as restic writes
    it is no list."""
    try:
        found = json.loads(listed)
        found = [] if found is None else found  # an empty store, as some versions say it
        numbers = [one["id"] for one in found]
        if not isinstance(found, list) or not all(map(SNAPSHOT_ID.fullmatch, numbers)):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise restic.CouldNotLook("unreachable", reached=True) from None
    return set(numbers)


Looks = list[tuple[BackupCopy, bool | restic.CouldNotLook]]


def _list(store: Repository, password: str) -> set[str] | None:
    """The snapshot numbers in the store; None when the storage says there is no store. Runs in a
    thread of its own and writes nothing."""
    listed = bytearray()
    try:
        with restic.opened(store.destination, password, store.path) as opened:
            try:
                opened.read("snapshots", "--json", most=restic.MOST_LIST, take=listed.extend)
            except restic.NoStoreThere:
                return None
        return _snapshots(listed)
    finally:
        connections.close_all()  # this thread's own, for the secrets


def _look_again(copies: list[BackupCopy], end: float) -> Looks:
    """A missing copy that is listed again counts only after a whole look, as a new one. Runs in a
    thread of its own and writes nothing; the looks of one store begin within the time of one."""
    end = min(end, time.monotonic() + restic.LOOK_SECONDS)
    looks: Looks = []
    try:
        for copy in copies:
            if time.monotonic() >= end:
                break
            try:
                looks.append((copy, looking._held(copy)))
            except restic.CouldNotLook as error:
                looks.append((copy, error))
                if looking.ends_destination(error):
                    break
        return looks
    finally:
        connections.close_all()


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
    # the files may have been laid there anew: only a new whole look at the locks lets it count.
    # The store's row first, as the look at the locks takes them.
    Repository.objects.filter(pk__in=[looked.repository_id]).update(locks_looked_at=None)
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
    # over "no answer" about a lock too: a later answer would clear it, and with it the failed list
    rows.exclude(unseen_why__in=VERDICTS).update(unseen_why=why)


def _compare(store: Repository, copies: list[BackupCopy], found: set[str]) -> None:
    seen = BackupCopy.objects.filter(pk__in=[one.pk for one in copies])
    mine = seen.exclude(unseen_why__in=LOCK_WORDS)
    mine.exclude(unseen_since=None).update(unseen_since=None, unseen_why="")
    for copy in copies:
        if copy.state == S.STORED and copy.snapshot not in found:
            _gone(copy)
    known = BackupCopy.objects.filter(repository=store).values_list("snapshot", flat=True)
    Repository.objects.filter(pk=store.pk).update(
        unknown_snapshots=len(found - set(known)), looked_at=timezone.now(), no_store_since=None
    )


def _no_store(store: Repository, copies: list[BackupCopy]) -> None:
    """One such answer can be the storage in maintenance: the copies stop counting, and the store
    stays due. A second one an hour later, with no answer of another kind between, says they are
    gone."""
    if any(one.state == S.STORED for one in copies):
        if store.no_store_since is None:
            with transaction.atomic():  # the word never stands without its hour
                _not_seen(copies, "no_store")
                Repository.objects.filter(pk=store.pk).update(no_store_since=timezone.now())
            return
        if store.no_store_since > timezone.now() - ASK_AGAIN:
            return
    _compare(store, copies, set())


def _another_answer(store: Repository) -> None:
    """Anything but "no store there" ends the wait for a second such answer."""
    Repository.objects.filter(pk=store.pk).update(no_store_since=None)


def _looked(looks: Looks) -> None:
    tried = BackupCopy.objects.filter(pk__in=[copy.pk for copy, _ in looks])
    tried.update(look_tried_at=timezone.now())
    for copy, there in looks:
        if isinstance(there, restic.CouldNotLook):
            _not_seen([copy], there.why)
        elif there:
            _back(copy)


Asked = tuple[Repository, list[BackupCopy]]


@dataclass
class _Run:
    end: float
    waiting: deque[Repository]
    running: dict[Future[set[str] | None], Asked] = field(default_factory=dict)
    # missing copies that a list showed again, and the one store whose looks are on
    back: deque[Asked] = field(default_factory=deque)
    whole: dict[Future[Looks], Asked] = field(default_factory=dict)
    # by destination: those not asked any more, then those that did not answer
    skipped: dict[int, list[Repository]] = field(default_factory=dict)
    failed: dict[int, list[Repository]] = field(default_factory=dict)
    # listed, and no look at their missing copies began: they stay due
    unlooked: list[Repository] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)

    def fill(self, pool: ThreadPoolExecutor) -> None:
        while self.waiting and len(self.running) < AT_ONCE and time.monotonic() < self.end:
            store = self.waiting.popleft()
            if store.destination_id in self.failed:
                self.skipped.setdefault(store.destination_id, []).append(store)
                continue
            try:
                # first, so that one that breaks here does not come first in every run
                Repository.objects.filter(pk=store.pk).update(look_tried_at=timezone.now())
                copies = _copies(store)
                password = vault.get(store.secret_name)
                self.running[pool.submit(_list, store, password)] = (store, copies)
            except Exception:  # one store never stops the others
                self.log(store)
        # one at a time: a whole look may take much more memory than a list
        while self.back and not self.whole and time.monotonic() < self.end:
            store, back = self.back.popleft()
            if store.destination_id in self.failed:
                self.unlooked.append(store)
                continue
            self.whole[pool.submit(_look_again, back, self.end)] = (store, back)

    def take_list(self, done: Future[set[str] | None]) -> None:
        store, copies = self.running.pop(done)
        try:
            try:
                found = done.result()
            except restic.CouldNotLook as error:
                _another_answer(store)
                _not_seen(copies, error.why)
                self.leave_out(store, error)
                return
            if found is None:
                _no_store(store, copies)
                return
            _compare(store, copies, found)
            back = [one for one in copies if one.state == S.MISSING and one.snapshot in found]
            if back:
                self.back.append((store, back))
        except Exception:
            self.log(store, copies)

    def take_looks(self, done: Future[Looks]) -> None:
        store, back = self.whole.pop(done)
        try:
            if not (looks := done.result()):
                self.unlooked.append(store)
            _looked(looks)
            for _, there in looks:
                if isinstance(there, restic.CouldNotLook):
                    self.leave_out(store, there)
        except Exception:
            # those that `_looked` brought back before it broke were seen
            self.log(store, back, only=S.MISSING)

    def keep_due(self) -> None:
        for store in [*self.unlooked, *(store for store, _ in self.back)]:
            Repository.objects.filter(pk=store.pk).update(looked_at=store.looked_at)

    def leave_out(self, store: Repository, error: restic.CouldNotLook) -> None:
        if looking.ends_destination(error):
            self.failed.setdefault(store.destination_id, []).append(store)

    def log(
        self, store: Repository, copies: list[BackupCopy] | None = None, only: str | None = None
    ) -> None:
        """A store, or the look at `copies` of it, broke: what was not seen says so."""
        logger.exception("store %s could not be listed", store.pk)
        self.broken.append(f"store {store.pk}")
        try:
            _another_answer(store)
            copies = _copies(store) if copies is None else copies
            if only:
                rows = BackupCopy.objects.filter(pk__in=[one.pk for one in copies], state=only)
                copies = list(rows)
            _not_seen(copies, "unreachable")
        except Exception:
            logger.exception("the copies of store %s could not be marked", store.pk)


def list_stores(end: float) -> list[str]:
    """List what is due until `end`; the stores that broke."""
    run = _Run(end, deque(_due()))
    with ThreadPoolExecutor(max_workers=AT_ONCE + 1) as pool:  # the lists and one whole look
        run.fill(pool)
        while run.running or run.whole:
            jobs: list[Future[Any]] = [*run.running, *run.whole]
            for done in wait(jobs, return_when=FIRST_COMPLETED).done:
                if done in run.running:
                    run.take_list(done)
                else:
                    run.take_looks(done)
            run.fill(pool)
    run.keep_due()
    for destination, failed in run.failed.items():
        untried = [s for s in run.waiting if s.destination_id == destination]
        looking.put_behind(Repository, [*run.skipped.get(destination, []), *untried, *failed])
    return run.broken
