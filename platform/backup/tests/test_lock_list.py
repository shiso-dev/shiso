"""The look at the locks lists a whole store, page by page, asks only about what it has not asked
before, and goes on where it was after a run that ended early."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.backup_storage_helpers import storage  # noqa: F401

from .lock_helpers import (
    DAY,
    FILES,
    Locks,
    bucket,
    closed,
    counts,
    rested,
    root,
    second_copy,
    send_to,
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
    return send_to(admin, server, restic)


def many(bucket: Locks, sent: Sent, number: int, **first: Any) -> list[str]:
    """So many files of one store, each written in its own second; `first` is said of the
    oldest."""
    start = timezone.now() - timedelta(hours=1)
    data = [f"data/{at:05}" for at in range(number - len(FILES))]
    names = [root(sent) + name for name in (*FILES, *data)]
    for at, key in enumerate(names):
        more = first if at == 0 else {}
        bucket.put(key, modified=start + timedelta(seconds=at), **more)
    return names


def test_2500_files_on_three_pages_and_only_new_ones_asked_again(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    files = many(bucket, sent, 2500)
    bucket.cut = True  # after the first page
    look()
    assert len(bucket.lists) > 1
    assert not counts(sent.copy)
    assert sent.copy.unseen_why != "not_locked" and not closed(sent)
    before = set(bucket.heads)
    bucket.cut, bucket.lists, bucket.heads = False, [], []
    connected: list[str] = bucket.connected  # type: ignore[attr-defined]
    made = len(connected)
    rested()
    look()
    assert counts(sent.copy)
    assert bucket.lists == [root(sent)] * 3
    assert before | set(bucket.heads) == set(files)
    assert len(connected) - made <= 40  # a connection stays open for the next question

    later = second_copy(sent, restic)
    new = [root(sent) + "data/new1", root(sent) + "data/new2"]
    for key in new:
        bucket.put(key)
    bucket.lists, bucket.heads = [], []
    look()
    assert counts(later)
    assert bucket.lists == [root(sent)] * 3  # the whole store: markers and files written over
    # the second of the newest file seen is looked at again
    assert set(new) <= set(bucket.heads) <= {*new, files[-1]}


def test_a_file_that_came_in_the_second_already_seen_is_still_asked_about(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    files = many(bucket, sent, 3)
    look()
    assert counts(sent.copy)
    later = second_copy(sent, restic)
    bucket.put(root(sent) + "data/late", modified=bucket.files[files[-1]][0].modified, mode="")
    look()
    assert later.__class__.objects.get(pk=later.pk).unseen_why == "not_locked"
    assert not counts(later)


@pytest.mark.parametrize("short", [False, True], ids=["all long enough", "the oldest too short"])
def test_a_run_that_ended_early_goes_on_where_it_was(
    sent: Sent, bucket: Locks, short: bool
) -> None:
    files = many(bucket, sent, 45, **({"until": timezone.now() + 50 * DAY} if short else {}))
    bucket.heads_left = 20
    look()
    assert not counts(sent.copy)
    assert not closed(sent)
    bucket.heads_left, bucket.heads = None, []
    rested()
    look()
    assert 0 < len(bucket.heads) < len(files)  # on, and not from the beginning
    # what the run before found about a file is not lost
    assert counts(sent.copy) is not short


def test_lists_above_16_mb_together_are_read(sent: Sent, bucket: Locks) -> None:
    many(bucket, sent, 100)
    bucket.page, bucket.padding = 10, 1_800_000  # ten answers of 1.8 MB
    look()
    assert len(bucket.lists) == 10
    assert counts(sent.copy)
