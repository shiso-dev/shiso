"""A copy on locked or shared storage counts only once SHISO has seen a lock on every file of its
store that restic needs; what the bucket or the destination says today is not asked."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from backup.models import Backup
from base.backup_storage import services
from base.backup_storage.models import Destination
from base.tests.backup_storage_helpers import storage  # noqa: F401

from .lock_helpers import (
    DAY,
    FILES,
    Locks,
    bucket,
    closed,
    counts,
    fill,
    rested,
    root,
    second_copy,
    send_to,
    store_of,
)
from .look_helpers import Restic, Sent, look, restic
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

pytestmark = pytest.mark.django_db
__all__ = [
    "_roles", "admin", "bucket", "names", "no_waiting", "one_connection", "recovery_key",
    "restic", "server", "storage", "world",
]  # fixtures  # fmt: skip


@pytest.fixture
def sent(admin: Any, server: Any, restic: Restic, bucket: Locks) -> Sent:  # noqa: F811
    found = send_to(admin, server, restic)
    assert store_of(found).period != "all"
    return found


def usable(sent: Sent) -> bool:
    return bool(sent.backup.state == Backup.State.USABLE)


def refused_as_unlocked(sent: Sent, *, was_usable: bool = False, word: str = "changeable") -> None:
    """The copy does not count and the store takes no more; `word`: what the destination keeps."""
    copy = sent.copy
    assert copy.unseen_why == "not_locked"
    assert not counts(copy) and copy.seen_at is not None  # it was found, only not safe
    assert usable(sent) is was_usable  # what could be restored still can be
    assert copy.state == "stored"  # it is there: nothing is sent again, nothing deleted
    assert closed(sent) and store_of(sent).closed_why
    where = Destination.objects.get(pk=copy.destination_id)
    assert where.protection == word and bool(where.protection_reason) is (word == "changeable")


def test_a_copy_whose_files_are_all_locked_counts(sent: Sent, bucket: Locks) -> None:
    fill(bucket, sent)
    look()
    assert bucket.lists and set(bucket.lists) == {root(sent)}
    assert set(bucket.heads) == {root(sent) + name for name in FILES}
    assert counts(sent.copy) and usable(sent)
    assert sent.copy.unseen_why == "" and not closed(sent)


def spoil(bucket: Locks, sent: Sent, case: str) -> None:
    here, before = root(sent), timezone.now() - timedelta(minutes=30)
    if case == "a file of this backup without a lock":
        bucket.put(here + "data/cd/cd1", modified=before, mode="")
    elif case == "a file of an earlier backup without a lock":
        bucket.put(here + "data/00/old", modified=before - 40 * DAY, mode="")
    elif case == "a lock that can be lifted":
        bucket.put(here + "data/cd/cd1", modified=before, mode="GOVERNANCE")
    elif case == "a file written over, both locked":
        bucket.put(here + "data/ab/ab1", modified=before)
    elif case == "a locked version written over an unlocked one":
        bucket.put(here + "data/cd/cd1", modified=before - DAY, mode="")
        bucket.put(here + "data/cd/cd1", modified=before)
    else:  # a marker over this file
        bucket.put(here + case, modified=before, marker=True)


@pytest.mark.parametrize(
    "case",
    [
        "a file of this backup without a lock",
        "a file of an earlier backup without a lock",
        "a lock that can be lifted",
        "a file written over, both locked",
        "a locked version written over an unlocked one",
        "config",
        "keys/k1",
        "index/i1",
        "data/ab/ab1",
    ],
)
def test_one_file_without_a_lock_and_the_copy_does_not_count(
    sent: Sent, bucket: Locks, case: str
) -> None:
    fill(bucket, sent)  # the bucket says it locks: what one file has counts, not that
    spoil(bucket, sent, case)
    # a hidden or written-over file says nothing about what the destination locks today, a version
    # without a lock does, also under a locked one
    unlocked = case.startswith(("a file of", "a lock that", "a locked version"))
    word = "changeable" if unlocked else "unchangeable"
    look()
    refused_as_unlocked(sent, word=word)
    look()
    refused_as_unlocked(sent, word=word)


@pytest.mark.parametrize("name", ["snapshots/s1", "locks/l1", "unlocked locks/l2"])
def test_what_restic_itself_removes_or_never_locks_does_no_harm(
    sent: Sent, bucket: Locks, name: str
) -> None:
    fill(bucket, sent)
    key = root(sent) + name.removeprefix("unlocked ")
    if name.startswith("unlocked"):
        bucket.put(key, mode="")
    else:
        bucket.put(key, marker=True)
    look()
    assert counts(sent.copy) and usable(sent)
    assert not closed(sent)


def test_a_later_look_that_finds_an_unlocked_file_takes_the_earlier_copy_too(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    fill(bucket, sent)
    look()
    assert counts(sent.copy)
    later = second_copy(sent, restic)
    bucket.put(root(sent) + "data/ee/ee1", mode="")
    look()
    refused_as_unlocked(sent, was_usable=True)
    later.refresh_from_db()
    assert later.unseen_why == "not_locked" and not counts(later)


def test_the_lock_must_last_as_long_as_the_backup_is_kept(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    """95 days from the backup's own end, a day less for a month's last evening. Later backups would
    stand on the same files, so the store takes no more; its earlier copy still counts."""
    now = timezone.now()
    Backup.objects.filter(pk=sent.backup.pk).update(received_at=now - 10 * DAY)
    later = second_copy(sent, restic)
    fill(bucket, sent, until=now + 92 * DAY)  # enough for the older one, two days short for the new
    look()
    assert counts(sent.copy)
    assert not counts(later)
    assert Backup.objects.get(pk=later.backup_id).state != "usable"
    later.refresh_from_db()
    assert later.unseen_why == "lock_short" and later.seen_at is not None
    assert closed(sent) and store_of(sent).closed_why
    # the storage does lock: its own test says whether for long enough
    assert Destination.objects.get(pk=later.destination_id).protection == "unchangeable"


def test_a_file_of_the_months_first_day_is_locked_long_enough_for_its_last_evening(
    sent: Sent, bucket: Locks
) -> None:
    fill(bucket, sent, modified=timezone.now() - 30 * DAY)  # locked for 95 days from now
    look()
    assert counts(sent.copy) and usable(sent)


@pytest.mark.parametrize("unlocked", [False, True], ids=["all locked", "one unlocked"])
def test_the_rule_stays_when_the_lock_is_taken_off_the_bucket(
    sent: Sent, bucket: Locks, unlocked: bool
) -> None:
    fill(bucket, sent)
    if unlocked:
        bucket.put(root(sent) + "data/cd/cd1", mode="")
    bucket.mode = ""
    services.look_again()
    where = Destination.objects.get(pk=sent.copy.destination_id)
    assert where.protection == "changeable"
    look()
    assert set(bucket.lists) == {root(sent)}
    assert counts(sent.copy) is not unlocked
    if unlocked:
        assert sent.copy.unseen_why == "not_locked" and closed(sent)


@pytest.mark.parametrize("unlocked", [False, True], ids=["all locked", "one unlocked"])
def test_a_shared_destination_needs_the_locks_also_for_a_store_without_a_month(
    admin: Any,  # noqa: F811
    server: Any,  # noqa: F811
    world: Any,  # noqa: F811
    restic: Restic,  # noqa: F811
    bucket: Locks,  # noqa: F811
    unlocked: bool,
) -> None:
    sent = send_to(admin, server, restic, locked=False)
    assert store_of(sent).period == "all"
    Destination.objects.filter(pk=sent.copy.destination_id).update(
        client=None, protection="unchangeable", protection_seen_at=timezone.now()
    )
    fill(bucket, sent)
    if unlocked:
        bucket.put(root(sent) + "data/cd/cd1", mode="")
    # another client's store beside it, and one whose name only begins like this one's
    others = root(sent).replace(f"/e{sent.env}/", f"/e{world.envs['B1-prod'].pk}/")
    beside = root(sent).rstrip("/") + "-2/"
    for other in (others, beside):
        bucket.put(other + "data/zz/zz1", mode="")
    look()
    assert bucket.lists and set(bucket.lists) == {root(sent)}
    assert not [key for key in bucket.heads if not key.startswith(root(sent))]
    if unlocked:
        refused_as_unlocked(sent)
        assert not services.destinations_for(server.env).filter(client=None).exists()
    else:
        assert counts(sent.copy) and usable(sent)


@pytest.mark.parametrize("how", ["no list", "no lock of a file"])
def test_a_storage_that_does_not_answer_changes_nothing(
    sent: Sent, bucket: Locks, how: str
) -> None:
    fill(bucket, sent)
    bucket.refuses_lists, bucket.refuses_heads = how == "no list", how != "no list"
    look()
    copy = sent.copy
    assert copy.unseen_why == "no_lock_answer" and copy.unseen_since
    assert copy.state == "stored" and not counts(copy) and not usable(sent)
    assert not closed(sent)
    assert Destination.objects.get(pk=copy.destination_id).protection == "unchangeable"
    bucket.refuses_lists = bucket.refuses_heads = False
    rested()
    look()
    assert counts(sent.copy) and usable(sent)
    assert (sent.copy.unseen_why, sent.copy.unseen_since) == ("", None)


def test_a_list_without_the_files_that_restic_found_proves_nothing(
    sent: Sent, bucket: Locks
) -> None:
    fill(bucket, sent)
    bucket.lists_nothing = True
    look()
    assert bucket.lists
    assert not counts(sent.copy) and not usable(sent)
    bucket.lists_nothing = False
    rested()
    look()
    assert counts(sent.copy) and usable(sent)
