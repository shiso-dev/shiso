"""The nightly run when a store is hostile, broken or gone: what it asks of SHISO's own host, how
long it may take and what it says about the copies."""

import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.management import CommandError
from django.db.models import F
from django.utils import timezone

from backup import looking, night
from backup import restic as program
from backup.models import Backup, BackupCopy, Repository
from backup.tests.test_destination_test import destination
from base.audit.models import AuditEvent
from base.vault import services as vault

from .look_helpers import Restic, Sent, again, look, restic, sent
from .night_helpers import (
    age,
    first_snapshot,
    further,
    listed,
    lists,
    next_night,
    number,
    seen,
)
from .test_look import store_row
from .test_night_many import Storage, many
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
GB = 1024**3


def clock(monkeypatch: Any) -> list[float]:
    """Made-up time for what a run may begin."""
    now = [0.0]
    made = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(looking, "time", made)
    monkeypatch.setattr(night, "time", made)
    return now


def hidden_and_back(restic: Restic, seen: Sent, more: int) -> None:
    """Missing copies that the list of their store shows again."""
    copies = [further(seen, n) for n in range(1, more + 1)]
    BackupCopy.objects.update(state="missing")
    held = [first_snapshot(seen.env), *listed(seen.env, *copies)]
    restic.holds(seen.store, seen.env, snapshots=held)


def test_looks_at_new_copies_leave_time_for_the_lists(
    seen: Sent, restic: Restic, world: Any, monkeypatch: Any
) -> None:
    env = world.envs["B1-prod"]
    where = destination(world.b, "Theirs", folder="theirs")
    store = store_row(env, where, "theirs")
    for n in range(1, 7):
        backup = again(
            Backup, seen.backup, name=f"b{n}", operation=None, database=None, environment=env
        )
        again(
            BackupCopy, seen.copy, backup=backup, destination=where, repository=store,
            seen_at=None, look_tried_at=None, snapshot=number(n),
        )  # fmt: skip
    now = clock(monkeypatch)

    def slow(copy: BackupCopy) -> bool:
        now[0] += 200
        raise program.CouldNotLook("wrong_key")

    monkeypatch.setattr(looking, "_held", slow)
    before = len(lists(restic))
    next_night()
    assert len(lists(restic)) == before + 1


def test_a_list_gets_less_memory_than_a_whole_look(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    hidden_and_back(restic, seen, 0)
    given: list[int] = []

    def noted(pid: int, limit: int, value: tuple[int, int]) -> None:
        if limit == 0:
            given.append(value[0])

    made = SimpleNamespace(RLIMIT_AS=0, RLIMIT_FSIZE=1, prlimit=noted)
    monkeypatch.setattr(program, "resource", made)
    next_night()
    assert seen.copy.state == "stored"
    # the nightly list, then the look: its own list and the manifest
    assert given == [2 * GB, 2 * GB, 4 * GB]


def test_whole_looks_run_one_at_a_time_beside_the_lists(seen: Sent, monkeypatch: Any) -> None:
    paths = [*many(seen, 5), seen.store]
    BackupCopy.objects.update(state="missing")
    age()
    storage = Storage(monkeypatch)
    lock, running, most, listed_by_then = threading.Lock(), [0], [0], list[int]()

    def held(copy: BackupCopy) -> bool:
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        end = time.monotonic() + 3
        while len(storage.asked) < len(paths) and time.monotonic() < end:
            time.sleep(0.01)
        listed_by_then.append(len(storage.asked))
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return True

    monkeypatch.setattr(looking, "_held", held)
    look()
    assert listed_by_then[0] == len(paths)  # a look holds up no list
    assert (most[0], len(listed_by_then)) == (1, len(paths))
    assert set(BackupCopy.objects.values_list("state", flat=True)) == {"stored"}


def test_the_looks_of_one_store_begin_within_the_time_of_one_look(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    hidden_and_back(restic, seen, 2)
    now = clock(monkeypatch)
    asked: list[int] = []

    def slow(copy: BackupCopy) -> bool:
        asked.append(copy.pk)
        now[0] += 200
        return True

    monkeypatch.setattr(looking, "_held", slow)
    next_night()
    assert len(asked) == 2  # the third waits for the next day


# a store that breaks ------------------------------------------------------------------------------


def test_a_store_that_breaks_says_so_on_its_copies(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    def broken(name: str) -> str:
        raise ValueError("no such secret")

    monkeypatch.setattr(vault, "get", broken)
    with pytest.raises(CommandError):
        next_night()
    copy = seen.copy
    assert (copy.state, copy.unseen_why, copy.counts) == ("stored", "unreachable", False)
    assert copy.unseen_since


def test_a_look_that_breaks_takes_nothing_from_the_copies_that_were_listed(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    back = further(seen, 1)
    BackupCopy.objects.filter(pk=back.pk).update(state="missing")
    restic.holds(
        seen.store, seen.env, snapshots=[first_snapshot(seen.env), *listed(seen.env, back)]
    )

    def broken(copy: BackupCopy) -> bool:
        raise ValueError("made up")

    monkeypatch.setattr(looking, "_held", broken)
    with pytest.raises(CommandError):
        next_night()
    assert (seen.copy.unseen_since, seen.copy.counts) == (None, True)
    assert BackupCopy.objects.get(pk=back.pk).unseen_why == "unreachable"


def test_a_snapshot_file_that_cannot_be_read_is_not_a_storage_that_is_away(
    seen: Sent, restic: Restic, world: Any, monkeypatch: Any
) -> None:
    said = "Fatal: failed to load snapshot 0000: invalid data returned"
    restic.holds(seen.store, seen.env, exit=1, say=said)
    env = world.envs["A1-stg"]
    store = store_row(env, seen.copy.destination, "staging")
    backup = again(
        Backup, seen.backup, name="of-staging", operation=None, database=None, environment=env
    )
    again(BackupCopy, seen.copy, backup=backup, repository=store, snapshot=number(1))
    restic.holds(store.path, env.pk, snapshots=[])
    age()
    # one store at a time, the broken one first: it has never been tried
    monkeypatch.setattr(night, "AT_ONCE", 1)
    Repository.objects.filter(pk=store.pk).update(look_tried_at=timezone.now())
    look()
    assert (seen.copy.state, seen.copy.unseen_why) == ("stored", "unreadable")
    assert Repository.objects.get(pk=store.pk).looked_at  # the destination is not left out


# no store there -----------------------------------------------------------------------------------


def later(minutes: int) -> None:
    """Time goes by since each copy's last answer."""
    ago = timedelta(minutes=minutes)
    BackupCopy.objects.update(look_tried_at=F("look_tried_at") - ago)
    Repository.objects.update(no_store_since=F("no_store_since") - ago)


def states() -> set[str]:
    return set(BackupCopy.objects.values_list("state", flat=True))


def test_one_answer_without_a_store_only_stops_its_copies_counting(
    seen: Sent, restic: Restic
) -> None:
    further(seen, 1)
    restic.forget()
    next_night()
    copy = seen.copy
    assert (states(), copy.unseen_why, copy.counts) == ({"stored"}, "no_store", False)
    assert copy.unseen_since
    assert not AuditEvent.objects.filter(action="backup.copy_missing").exists()


def test_a_second_such_answer_an_hour_later_makes_them_missing(seen: Sent, restic: Restic) -> None:
    further(seen, 1)
    restic.forget()
    next_night()
    before = len(lists(restic))
    later(15)
    look()
    assert len(lists(restic)) == before + 1  # the store stays due
    assert states() == {"stored"}
    later(46)  # an hour after the first answer, not after the one between
    look()
    assert states() == {"missing"}
    later(90)
    look()
    assert len(lists(restic)) == before + 2  # listed: now it waits a day


@pytest.mark.parametrize("between", ["a failure", "a list"])
def test_an_answer_of_another_kind_starts_anew(seen: Sent, restic: Restic, between: str) -> None:
    restic.forget()
    next_night()
    later(61)
    if between == "a failure":
        restic.holds(seen.store, seen.env, exit=1)
        look()
    else:
        restic.holds(seen.store, seen.env)
        look()
        assert seen.copy.counts
        age()
    restic.forget()
    look()
    assert (seen.copy.state, seen.copy.unseen_why) == ("stored", "no_store")
    later(61)
    look()
    assert seen.copy.state == "missing"


def test_a_store_without_an_answer_goes_behind_those_that_wait_longer(
    seen: Sent, restic: Restic, world: Any, monkeypatch: Any
) -> None:
    env = world.envs["A1-stg"]
    store = store_row(env, seen.copy.destination, "staging")
    backup = again(
        Backup, seen.backup, name="of-staging", operation=None, database=None, environment=env
    )
    again(BackupCopy, seen.copy, backup=backup, repository=store, snapshot=number(1))
    restic.forget()
    restic.holds(store.path, env.pk, snapshots=[])
    age()
    a_day_ago = timezone.now() - timedelta(days=1)
    Repository.objects.filter(pk=store.pk).update(looked_at=timezone.now(), look_tried_at=a_day_ago)
    look()  # only the store that is gone is due
    Repository.objects.filter(pk=store.pk).update(looked_at=a_day_ago)
    monkeypatch.setattr(night, "AT_ONCE", 1)
    before = len(restic.runs())
    look()
    order = [next(a for a in r["argv"] if a.startswith("s3:")) for r in restic.runs()[before:]]
    assert [a.rsplit("/", 1)[1] for a in order] == ["staging", seen.store.rsplit("/", 1)[1]]


def test_a_store_with_only_missing_copies_that_is_gone_waits_a_day(
    seen: Sent, restic: Restic
) -> None:
    BackupCopy.objects.update(state="missing")
    restic.forget()
    next_night()
    before = len(lists(restic))
    look()
    assert len(lists(restic)) == before
