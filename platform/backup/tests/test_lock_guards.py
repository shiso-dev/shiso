"""What a storage answers about its files is hostile: an answer that cannot be read says nothing.
And what surrounds the look at the locks: the order in a run, one store's error, a send that was
planned for a store that closed."""

from collections.abc import Callable
from typing import Any

import pytest
from django.utils import timezone

from backup import locks, looking
from backup.models import BackupCopy, Repository
from base.backup_storage.models import Destination
from base.tests.backup_storage_helpers import (
    SECRET,
    storage,  # noqa: F401
)

from .lock_helpers import Locks, bucket, closed, counts, fill, send_to, store_of
from .look_helpers import Restic, Sent, look, restic
from .test_lock_closed import close, waiting_copy
from .test_send import (
    Sending,
    _roles,
    admin,
    broke,
    names,
    no_waiting,
    one_connection,
    ready,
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


Reply = tuple[int, dict[str, str], bytes]


def rewritten(bucket: Locks, change: Callable[[bytes], bytes]) -> None:
    """Every list of the bucket, changed."""
    real = bucket._list

    def bad(query: dict[str, str]) -> Reply:
        status, headers, body = real(query)
        return status, headers, change(body)

    bucket._list = bad  # type: ignore[method-assign]


def swapped(old: bytes, new: bytes) -> Callable[[Locks, Sent], None]:
    return lambda bucket, sent: rewritten(bucket, lambda body: body.replace(old, new, 1))


def same_mark(bucket: Locks, sent: Sent) -> None:
    more = (
        b"<IsTruncated>true</IsTruncated><NextKeyMarker>k</NextKeyMarker>"
        b"<NextVersionIdMarker>v</NextVersionIdMarker>"
    )
    rewritten(bucket, lambda body: body.replace(b"<IsTruncated>false</IsTruncated>", more))


def too_large(bucket: Locks, sent: Sent) -> None:
    bucket.padding = 2_100_000


def another_version(bucket: Locks, sent: Sent) -> None:
    real = bucket._head

    def bad(key: str, version: str) -> Reply:
        status, headers, body = real(key, version)
        return status, headers | {"x-amz-version-id": "other"}, body

    bucket._head = bad  # type: ignore[method-assign]


def dated(text: bytes) -> Callable[[Locks, Sent], None]:
    def spoil(bucket: Locks, sent: Sent) -> None:
        def change(body: bytes) -> bytes:
            head, _, rest = body.partition(b"<LastModified>")
            return head + b"<LastModified>" + text + rest[rest.index(b"<") :]

        rewritten(bucket, change)

    return spoil


@pytest.mark.parametrize(
    "spoil",
    [
        swapped(b"<IsTruncated>false</IsTruncated>", b""),
        swapped(b"<Key>", b"<Key>elsewhere/"),
        swapped(b"</Version>", b""),
        same_mark,
        too_large,
        another_version,
        dated(b"yesterday"),
        dated(b"0001-01-01T00:00:00+14:00"),
    ],
    ids=["no end said", "outside", "cut", "same mark", "large", "version", "date", "overflow"],
)
def test_an_answer_that_cannot_be_read_says_nothing(
    sent: Sent, bucket: Locks, caplog: Any, spoil: Callable[[Locks, Sent], None]
) -> None:
    fill(bucket, sent)
    spoil(bucket, sent)
    look()
    assert sent.copy.unseen_why == "no_lock_answer" and not counts(sent.copy)
    assert not closed(sent)
    assert Destination.objects.get(pk=sent.copy.destination_id).protection == "unchangeable"
    assert "could not be looked at" in caplog.text and SECRET not in caplog.text


def test_a_store_that_waited_is_looked_at_before_the_copies(
    sent: Sent, bucket: Locks, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(bucket, sent)
    bucket.refuses_lists = True
    look()
    bucket.refuses_lists, bucket.lists = False, []
    Repository.objects.update(locks_failed_at=None)
    order: list[int] = []

    def noted(copy: BackupCopy) -> bool:
        order.append(len(bucket.lists))
        return True

    monkeypatch.setattr(looking, "_look", noted)
    BackupCopy.objects.filter(pk=waiting_copy(sent).pk).update(
        state="stored", snapshot="c" * 64, checked_at=timezone.now(),
        repository=store_of(sent),
    )  # fmt: skip
    look()
    assert order == [1] and counts(sent.copy)


def test_one_store_that_breaks_does_not_stop_the_next(
    sent: Sent, bucket: Locks, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = store_of(sent), store_of(sent)
    second.destination_id = first.destination_id + 1
    asked: list[int] = []

    def broken(store: Any, last: float) -> bool:
        asked.append(store.destination_id)
        raise RuntimeError("made up")

    monkeypatch.setattr(locks, "_waiting", lambda: [first, second])
    monkeypatch.setattr(locks, "_look", broken)
    assert len(locks.look_at_locks(set(), float("inf"))) == 2
    assert asked == [first.destination_id, second.destination_id]


def test_a_destination_proven_again_keeps_its_word(sent: Sent, bucket: Locks) -> None:
    store = close(sent, bucket)
    where = Destination.objects.filter(pk=store.destination_id)
    where.update(protection="unchangeable", protection_seen_at=timezone.now())
    look()
    assert where.get().protection == "unchangeable"


def test_a_send_that_lost_its_store_is_sent_again(
    sent: Sent,
    server: Any,
    bucket: Locks,  # noqa: F811
) -> None:
    copy = waiting_copy(sent)
    ready()
    sending = Sending(copy)
    close(sent, bucket)
    sending.ends(broke("no_secrets"))
    copy.refresh_from_db()
    assert (copy.state, copy.error) == ("waiting", "no_secrets") and copy.retry_at
