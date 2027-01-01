"""The nightly list beside the look at the locks: each keeps to its own words, and what one finds
never lets a copy count that the other does not."""

from datetime import timedelta
from typing import Any

import pytest
from django.db.models import F
from django.utils import timezone

from backup import send, services
from backup.models import BackupCopy, Repository
from base.backup_storage.models import Destination
from base.tests.backup_storage_helpers import storage  # noqa: F401

from .lock_helpers import Locks, bucket, counts, fill, rested, root, send_to, store_of
from .look_helpers import Restic, Sent, look, restic
from .night_helpers import age
from .test_look import store_row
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
    "restic", "server", "storage", "world",
]  # fixtures  # fmt: skip


@pytest.fixture
def sent(admin: Any, server: Any, restic: Restic, bucket: Locks) -> Sent:  # noqa: F811
    """A copy on locked storage that SHISO saw, with every file locked."""
    found = send_to(admin, server, restic)
    fill(bucket, found)
    look()
    assert counts(found.copy)
    return found


def night() -> None:
    """A day goes by for the lists and for the looks at the locks."""
    day = timedelta(hours=25)
    Repository.objects.update(
        locks_looked_at=F("locks_looked_at") - day, locks_tried_at=F("locks_tried_at") - day
    )
    BackupCopy.objects.update(checked_at=F("checked_at") - day)
    age()
    look()


@pytest.mark.parametrize("closed", [False, True])
def test_the_copies_of_a_store_that_is_gone_become_missing(
    sent: Sent, restic: Restic, bucket: Locks, closed: bool
) -> None:
    if closed:
        Repository.objects.update(closed_at=timezone.now(), closed_why="not_locked")
    restic.forget()
    bucket.files.clear()
    night()
    copy = sent.copy
    assert (copy.state, copy.unseen_why in ("no_store", "not_locked")) == ("stored", True)
    Repository.objects.update(no_store_since=F("no_store_since") - timedelta(minutes=61))
    rested()
    look()
    assert sent.copy.state == "missing"


def test_a_snapshot_found_again_counts_only_after_a_new_look_at_the_locks(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    restic.holds(sent.store, sent.env, snapshots=[])
    age()
    look()
    assert sent.copy.state == "missing"
    key = root(sent) + "snapshots/s1"
    del bucket.files[key]
    bucket.put(key, modified=timezone.now() - timedelta(hours=2), mode="")
    restic.holds(sent.store, sent.env)
    age()
    look()
    copy = sent.copy
    assert (copy.state, copy.unseen_why, counts(copy)) == ("stored", "not_locked", False)


@pytest.mark.parametrize("listed", [True, False])
def test_the_list_keeps_a_verdict_of_the_locks(
    sent: Sent, restic: Restic, monkeypatch: Any, listed: bool
) -> None:
    Repository.objects.update(closed_at=timezone.now(), closed_why="not_locked")
    BackupCopy.objects.update(unseen_why="not_locked", unseen_since=timezone.now())
    told: list[int] = []
    monkeypatch.setattr(services, "left_without", lambda copy: told.append(copy.pk))
    if not listed:
        restic.holds(sent.store, sent.env, exit=1)
    age()
    look()
    copy = sent.copy
    assert (copy.state, copy.unseen_why, bool(copy.unseen_since)) == ("stored", "not_locked", True)
    assert not told  # only a copy that becomes missing is judged


def test_a_store_that_could_not_be_listed_keeps_the_lists_word_and_is_asked_for_its_locks(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    restic.holds(sent.store, sent.env, exit=1)
    night()
    assert store_of(sent).locks_looked_at > timezone.now() - timedelta(minutes=5)
    bucket.refuses_lists = True
    night()
    assert sent.copy.unseen_why == "unreachable"


def test_a_store_without_an_answer_about_its_locks_is_listed(sent: Sent, bucket: Locks) -> None:
    bucket.refuses_lists = True
    night()
    assert store_of(sent).looked_at > timezone.now() - timedelta(minutes=5)


def test_a_hidden_file_does_not_end_the_nightly_look_at_the_others(
    sent: Sent, bucket: Locks
) -> None:
    bucket.put(root(sent) + "index/i1", marker=True)
    bucket.put(root(sent) + "data/zz/new", mode="")
    night()
    assert sent.copy.unseen_why == "not_locked"
    where = Destination.objects.get(pk=sent.copy.destination_id)
    assert where.protection == "changeable"  # the unlocked file beside the hidden one was asked


def test_a_closed_store_is_listed_like_the_others(sent: Sent, restic: Restic) -> None:
    Repository.objects.update(closed_at=timezone.now(), closed_why="lock_short")
    restic.holds(sent.store, sent.env, snapshots=[])
    night()
    assert sent.copy.state == "missing"


def test_a_send_is_sent_again_when_the_store_planned_for_it_is_closed(sent: Sent) -> None:
    """A copy that was seen keeps its old store while it is sent to the next one."""
    old = store_row(sent.server.env, sent.copy.destination, "older")
    BackupCopy.objects.update(state="waiting", repository=old, operation=sent.operation)
    Repository.objects.exclude(pk=old.pk).update(closed_at=timezone.now())
    send._ended(sent.copy, "no_secrets", "")
    assert (sent.copy.state, sent.copy.operation) == ("waiting", None)
