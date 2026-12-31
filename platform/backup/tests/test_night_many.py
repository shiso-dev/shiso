"""Many stores in one night: how many at once, which first, what a run that ends leaves for the
next, a destination that is away, and what the database is asked."""

import contextlib
import json
import random
import threading
import time
from collections import Counter
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.db.backends.utils import CursorWrapper
from django.utils import timezone

from backup import looking
from backup import restic as program
from backup.models import Backup, BackupCopy, Repository
from backup.tests.test_destination_test import destination
from base.vault import services as vault

from .look_helpers import Restic, Sent, look, restic, sent, snapshot
from .night_helpers import (
    DAY,
    age,
    first_snapshot,
    further,
    has_looked_at,
    listed,
    lists,
    number,
    seen,
)
from .test_send import (
    _roles,
    admin,
    names,
    no_waiting,
    one_connection,
    recovery_key,
    server,
    world,
)

pytestmark = pytest.mark.django_db(transaction=True)
__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "restic", "seen",
    "sent", "server", "world",
]  # fixtures  # fmt: skip


def many(sent: Sent, count: int, where: Any = None, name: str = "shiso-test") -> list[str]:
    """`count` further stores, each with one seen copy; their paths."""
    first, copy = sent.backup, sent.copy
    where = where or copy.destination
    now = timezone.now()
    stores = Repository.objects.bulk_create(
        Repository(
            environment_id=sent.env,
            destination=where,
            key=f"{name[:6]}{n}",
            period="all",
            path=f"{name}/{n}",
            ready_at=now,
            stored_at=now,
        )  # fmt: skip
        for n in range(count)
    )
    backups = []
    for n in range(count):
        row = Backup.objects.get(pk=first.pk)
        row.pk, row.operation, row.database = None, None, None
        row.name = f"20990101T000000Z-{name[:6]}{n}"
        row._state.adding = True
        backups.append(row)
    backups = Backup.objects.bulk_create(backups)
    BackupCopy.objects.bulk_create(
        BackupCopy(
            backup=backup,
            destination=where,
            repository=store,
            state="stored",
            snapshot=number(store.pk),
            checked_at=now,
            seen_at=now - DAY,
        )  # fmt: skip
        for backup, store in zip(backups, stores, strict=True)
    )
    return [store.path for store in stores]


def waiting(paths: list[str]) -> None:
    """The stores were listed a day ago, the first of these the longest ago."""
    if not has_looked_at():
        return
    now = timezone.now()
    for rank, path in enumerate(paths):
        at = now - DAY - timedelta(minutes=len(paths) - rank)
        Repository.objects.filter(path=path).update(**{"looked_at": at})


class Storage:
    """In place of restic: it answers in this process, so that hundreds of stores take no time."""

    def __init__(self, monkeypatch: Any, wait: float = 0.0, at_once: int = 0) -> None:
        self.asked: list[str] = []
        self.most, self.now, self.wait = 0, 0, wait
        self.lock = threading.Lock()
        self.together = threading.Barrier(at_once, timeout=5) if at_once else None
        self.held: dict[str, list[dict[str, Any]]] = {}
        of = ("repository__path", "snapshot", "backup__environment_id", "backup__name")
        for path, one, env, name in BackupCopy.objects.values_list(*of):
            self.held.setdefault(path, []).append(snapshot(env, id=one, tags=[name]))
        monkeypatch.setattr(program, "opened", self.opened)
        monkeypatch.setattr(vault, "get", lambda name: "made-up")

    @contextlib.contextmanager
    def opened(self, where: Any, password: str, path: str) -> Iterator[Any]:
        storage = self

        class Store:
            def read(self, *words: str, most: int, take: Any) -> None:
                assert words[0] == "snapshots"
                with storage.lock:
                    storage.asked.append(path)
                    storage.now += 1
                    storage.most = max(storage.most, storage.now)
                try:
                    if storage.together:
                        with contextlib.suppress(threading.BrokenBarrierError):
                            storage.together.wait()
                    time.sleep(storage.wait)
                    if path.startswith("dead/"):
                        raise program.CouldNotLook("unreachable")
                    take(json.dumps(storage.held.get(path, [])).encode())
                finally:
                    with storage.lock:
                        storage.now -= 1

        yield Store()


def test_500_stores_are_listed_in_one_run_four_at_a_time_the_longest_waiting_first(
    seen: Sent, monkeypatch: Any
) -> None:
    paths = [*many(seen, 499), seen.store]
    random.Random(1).shuffle(paths)
    age()
    waiting(paths)
    storage = Storage(monkeypatch, wait=0.002, at_once=4)
    look()
    assert Counter(storage.asked) == Counter(paths)
    assert storage.most == 4
    # four run together, so their order among themselves is free
    place = {path: at for at, path in enumerate(storage.asked)}
    assert max(abs(place[path] - rank) for rank, path in enumerate(paths)) < 12
    assert set(BackupCopy.objects.values_list("state", flat=True)) == {"stored"}


def test_what_a_run_had_no_time_for_comes_in_the_next(seen: Sent, monkeypatch: Any) -> None:
    paths = [*many(seen, 39), seen.store]
    age()
    waiting(paths)
    storage = Storage(monkeypatch, wait=0.2)
    monkeypatch.setattr(looking, "RUN_SECONDS", 1)
    look()
    first = list(storage.asked)
    assert 0 < len(first) < len(paths)
    assert set(first[:4]) == set(paths[:4])
    storage.asked, storage.wait = [], 0.0
    monkeypatch.setattr(looking, "RUN_SECONDS", 1200)
    look()
    assert Counter(storage.asked) == Counter(set(paths) - set(first))


def test_a_destination_that_is_away_holds_up_nothing_and_not_itself_for_ever(
    seen: Sent, monkeypatch: Any
) -> None:
    client = seen.server.env.client
    dead = many(seen, 20, destination(client, "Dead", folder="dead"), "dead")
    age()
    waiting([*dead, seen.store])
    storage = Storage(monkeypatch, wait=0.05)
    look()
    first = list(storage.asked)
    assert seen.store in first
    assert 0 < len(first) - 1 <= 8  # it is left out once it did not answer
    storage.asked = []
    look()  # a quarter of an hour later
    assert seen.store not in storage.asked
    assert storage.asked and storage.asked[0] not in first


def test_the_database_is_not_asked_more_when_a_store_has_more_copies(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    asked: list[str] = []
    for name in ("execute", "executemany"):
        real = getattr(CursorWrapper, name)

        def counted(self: Any, sql: Any, *args: Any, real: Any = real) -> Any:
            asked.append(str(sql))
            return real(self, sql, *args)

        monkeypatch.setattr(CursorWrapper, name, counted)

    def night_of(copies: list[BackupCopy]) -> int:
        held = [first_snapshot(seen.env), *listed(seen.env, *copies)]
        restic.holds(seen.store, seen.env, snapshots=held)
        age()
        before = len(lists(restic))
        asked.clear()
        look()
        assert len(lists(restic)) == before + 1
        return len(asked)

    copies = [further(seen, n) for n in range(1, 4)]
    night_of(copies)  # the first night also reads what is kept in memory after it
    few = night_of(copies)
    copies += [further(seen, n) for n in range(4, 31)]
    assert night_of(copies) <= few
