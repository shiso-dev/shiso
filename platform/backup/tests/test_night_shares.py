"""One run holds the lists and the looks at the locks: which words each may write, which stores each
leaves out and how much of the run each may take."""

import time
from typing import Any

import pytest
from django.db.models import F
from django.utils import timezone

from backup import locks, looking, night
from backup import restic as program
from backup.models import BackupCopy, Repository
from base.tests.backup_storage_helpers import storage  # noqa: F401

from .lock_helpers import Locks, bucket, counts, store_of
from .look_helpers import Restic, Sent, look, restic
from .test_night_locks import night as a_day_later
from .test_night_locks import sent
from .test_night_review import clock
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
    "_roles", "admin", "bucket", "names", "no_waiting", "one_connection", "recovery_key",
    "restic", "sent", "server", "storage", "world",
]  # fixtures  # fmt: skip


def test_a_failed_list_takes_the_word_of_a_lock_look_without_an_answer(
    sent: Sent, restic: Restic
) -> None:
    BackupCopy.objects.update(unseen_why=locks.NO_ANSWER, unseen_since=timezone.now())
    Repository.objects.update(locks_looked_at=None, looked_at=None)
    BackupCopy.objects.update(seen_at=F("seen_at") - night.EVERY * 2)
    restic.holds(sent.store, sent.env, exit=1)
    end = time.monotonic() + 100
    night.list_stores(end)  # the list fails
    locks.look_at_locks(set(), end)  # and after it the locks answer well
    copy = sent.copy
    assert (copy.unseen_why, counts(copy)) == ("unreachable", False)


def test_a_look_at_a_new_copy_that_fails_leaves_the_locks_of_its_destination(
    sent: Sent, monkeypatch: Any
) -> None:
    def away(copy: BackupCopy) -> bool:
        raise program.CouldNotLook("unreachable")

    monkeypatch.setattr(looking, "_held", away)
    BackupCopy.objects.update(seen_at=None)  # a copy to look at, on the same destination
    asked: list[set[int]] = []
    real = locks.look_at_locks

    def noted(left_out: set[int], end: float, last: float | None = None) -> list[str]:
        asked.append(set(left_out))
        return real(left_out, end, last)

    monkeypatch.setattr(locks, "look_at_locks", noted)
    look()
    assert asked == [set(), set()]


def test_the_locks_before_the_copies_end_within_their_share_and_the_stores_are_still_listed(
    sent: Sent, restic: Restic, monkeypatch: Any
) -> None:
    before = timezone.now()
    shares: list[float] = []
    real = locks.look_at_locks
    clock(monkeypatch)  # the run begins at 0

    def noted(left_out: set[int], end: float, last: float | None = None) -> list[str]:
        shares.append(end + program.LOOK_SECONDS if last is None else last)
        return real(left_out, end, last)

    monkeypatch.setattr(locks, "look_at_locks", noted)
    a_day_later()
    assert shares[0] <= locks.FIRST_SECONDS
    assert store_of(sent).looked_at > before


def test_a_daily_look_at_the_locks_that_fails_rests_for_an_hour(sent: Sent, bucket: Locks) -> None:
    bucket.refuses_lists = True
    a_day_later()
    bucket.refuses_lists, bucket.lists = False, []
    look()
    assert not bucket.lists
