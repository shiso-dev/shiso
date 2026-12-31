"""More of what a storage and a login can answer about a store's files: a file sent twice, one
dated back, a lock that may not be read, and what a closed store leaves behind."""

from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.utils import timezone

from backup.models import BackupCopy, Repository
from base.audit.models import AuditEvent
from base.backup_storage import s3
from base.backup_storage.connection import StorageError
from base.backup_storage.models import Destination
from base.backup_storage.rclone import TOOK_TOO_LONG, UNREACHABLE
from base.tests.backup_storage_helpers import storage  # noqa: F401
from base.tests.test_backup_storage_protection import main, tested

from .lock_helpers import (
    DAY,
    Locks,
    bucket,
    closed,
    counts,
    fill,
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
    "_roles", "admin", "bucket", "main", "names", "no_waiting", "one_connection", "recovery_key",
    "restic", "server", "storage", "world",
]  # fixtures  # fmt: skip

Reply = tuple[int, dict[str, str], bytes]
UNSAID = (400, b"<Error><Code>NoSuchObjectLockConfiguration</Code></Error>")
PAGE = (200, b"<html>Sign in to this network</html>")
CUT = (200, b"<Retention><Mode>COMPLIANCE</Mode></Retention>" + b" " * s3.BODY_LIMIT)
DENIED = (403, b"<Error><Code>AccessDenied</Code></Error>")


@pytest.fixture
def sent(admin: Any, server: Any, restic: Restic, bucket: Locks) -> Sent:  # noqa: F811
    return send_to(admin, server, restic)


def protection(sent: Sent) -> str:
    return str(Destination.objects.get(pk=sent.copy.destination_id).protection)


def test_a_store_that_cannot_be_read_does_not_stop_the_copies_beside_it(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    fill(bucket, sent)
    later = second_copy(sent, restic)
    BackupCopy.objects.filter(pk=sent.copy_id).update(seen_at=timezone.now())
    bucket.refuses_lists = True
    look()
    later.refresh_from_db()
    assert later.seen_at


def said(bucket: Locks, sizes: dict[str, int]) -> None:
    """Each version of the named file has an ETag, and the size given for it, oldest first."""
    real = bucket._list

    def listed(query: dict[str, str]) -> Reply:
        status, headers, body = real(query)
        for key, found in bucket.files.items():
            if key.endswith(tuple(sizes)):
                for at, one in enumerate(found):
                    size = sizes[next(n for n in sizes if key.endswith(n))] * (at + 1)
                    old = f"<VersionId>{one.id}</VersionId>".encode()
                    more = f'<ETag>"abc"</ETag><Size>{size or 7}</Size>'.encode()
                    body = body.replace(old, old + more)
        return status, headers, body

    bucket._list = listed  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("older", "size", "why"),
    [("COMPLIANCE", 0, ""), ("", 0, "not_locked"), ("COMPLIANCE", 1, "not_locked")],
    ids=["equal", "the older unlocked", "another size"],
)
def test_a_file_sent_twice_is_one_file(
    sent: Sent, bucket: Locks, older: str, size: int, why: str
) -> None:
    fill(bucket, sent)
    before = timezone.now() - timedelta(minutes=30)
    bucket.put(root(sent) + "data/cd/cd1", modified=before - DAY, mode=older)
    bucket.put(root(sent) + "data/cd/cd1", modified=before)
    said(bucket, {"data/cd/cd1": size})
    look()
    assert sent.copy.unseen_why == why
    assert counts(sent.copy) is not bool(why) and closed(sent) is bool(why)


def test_a_file_that_arrives_with_an_older_date_is_asked_about(
    sent: Sent, restic: Restic, bucket: Locks
) -> None:
    fill(bucket, sent)
    look()
    assert counts(sent.copy)
    later = second_copy(sent, restic)
    bucket.put(root(sent) + "data/old", modified=timezone.now() - DAY, mode="GOVERNANCE")
    look()
    later.refresh_from_db()
    assert later.unseen_why == "not_locked" and not counts(later)


def retention(bucket: Locks, answer: tuple[int, bytes]) -> None:
    real = bucket.answer

    def answered(method: str, path: str, headers: Any, data: bytes) -> Reply:
        query = parse_qs(urlsplit(path).query, keep_blank_values=True)
        if "retention" in query:
            return answer[0], {}, answer[1]
        return real(method, path, headers, data)

    bucket.answer = answered  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("answer", "why", "shut"),
    [
        (DENIED, "no_lock_answer", False),
        (UNSAID, "not_locked", True),
        (PAGE, "no_lock_answer", False),
        (CUT, "no_lock_answer", False),
    ],
    ids=["may not be read", "there is none", "not an answer", "cut off"],
)
def test_without_the_headers_the_retention_is_asked(
    sent: Sent, bucket: Locks, answer: tuple[int, bytes], why: str, shut: bool
) -> None:
    fill(bucket, sent)
    bucket.put(root(sent) + "data/cd/cd1", mode="")
    retention(bucket, answer)
    look()
    assert sent.copy.unseen_why == why and closed(sent) is shut
    assert protection(sent) == ("changeable" if shut else "unchangeable")


def test_the_test_says_that_the_lock_of_a_file_may_not_be_read(
    main: Any, storage: Any  # noqa: F811
) -> None:  # fmt: skip
    storage.lock()
    real = storage._object

    def unread(method: str, key: str, query: Any, headers: Any, data: bytes) -> Reply:
        if "retention" in query:
            return DENIED[0], {}, DENIED[1]
        status, found, body = real(method, key, query, headers, data)
        return status, {k: v for k, v in found.items() if "object-lock" not in k}, body

    storage._object = unread
    assert tested(main)[1:] == ("changeable", "The login may not read the lock of a file.")


def test_a_login_that_may_not_list_is_not_unchangeable(
    main: Any, storage: Any  # noqa: F811
) -> None:  # fmt: skip
    storage.lock()
    storage.refuses_lists = True
    assert tested(main)[1:] == ("changeable", s3.NOT_LISTED)


def events() -> list[dict[str, Any]]:
    rows = AuditEvent.objects.filter(action="backup.store_closed")
    return [row.detail for row in rows.order_by("pk")]


@pytest.mark.parametrize("why", ["not_locked", "lock_short"])
def test_closing_a_store_leaves_one_event(sent: Sent, bucket: Locks, why: str) -> None:
    short = {"until": timezone.now() + 50 * DAY} if why == "lock_short" else {}
    fill(bucket, sent, **short)
    if why == "not_locked":
        bucket.put(root(sent) + "data/cd/cd1", mode="")
    look()
    look()
    wanted = {
        "environment": sent.env, "destination": sent.copy.destination_id, "number": 1,
        "reason": why,
    }  # fmt: skip
    assert events() == [wanted]


@pytest.mark.parametrize(
    ("case", "word"),
    [("hidden", "unchangeable"), ("older than the test", "unchangeable"),
     ("younger than the test", "changeable"), ("an old one and a young one", "changeable"),
     ("the last test failed", "changeable")],
)  # fmt: skip
def test_only_a_file_unlocked_since_the_last_test_takes_the_destinations_word(
    sent: Sent, bucket: Locks, case: str, word: str
) -> None:
    fill(bucket, sent)
    now = timezone.now()
    Destination.objects.filter(pk=sent.copy.destination_id).update(
        tested_at=now - DAY, test_ok=case != "the last test failed"
    )
    if case == "hidden":
        bucket.put(root(sent) + "index/i1", marker=True)
    if case in ("older than the test", "an old one and a young one", "the last test failed"):
        bucket.put(root(sent) + "data/00/old", modified=now - 2 * DAY, mode="")
    if case in ("younger than the test", "an old one and a young one"):
        bucket.put(root(sent) + "data/zz/new", mode="")
    look()
    assert sent.copy.unseen_why == "not_locked" and closed(sent)
    assert protection(sent) == word


def test_after_a_failed_look_a_store_rests_for_an_hour(sent: Sent, bucket: Locks) -> None:
    fill(bucket, sent)
    bucket.refuses_lists = True
    look()
    bucket.refuses_lists, bucket.lists = False, []
    look()
    assert not bucket.lists
    Repository.objects.update(locks_failed_at=timezone.now() - timedelta(minutes=61))
    look()
    assert counts(sent.copy)


@pytest.mark.parametrize("marker_first", [True, False])
def test_a_snapshot_with_a_marker_in_its_history_is_asked_about(
    sent: Sent, bucket: Locks, marker_first: bool
) -> None:
    fill(bucket, sent)
    for marker in (marker_first, not marker_first):
        bucket.put(root(sent) + "snapshots/s2", marker=marker, mode="" if marker else "GOVERNANCE")
    look()
    assert sent.copy.unseen_why == "not_locked" and not counts(sent.copy) and closed(sent)


def test_an_unlocked_file_is_kept_when_a_later_question_fails(sent: Sent, bucket: Locks) -> None:
    fill(bucket, sent)
    now = timezone.now()
    Destination.objects.filter(pk=sent.copy.destination_id).update(
        tested_at=now - DAY, test_ok=True
    )
    bucket.put(root(sent) + "data/00/old", modified=now - 2 * DAY, mode="")
    real = bucket._head

    def head(key: str, version: str) -> Reply:
        return (500, {}, b"") if key.endswith("data/ab/ab1") else real(key, version)

    bucket._head = head  # type: ignore[method-assign]
    look()
    assert sent.copy.unseen_why == "not_locked" and closed(sent)


def test_a_list_without_the_test_file_is_not_unchangeable(
    main: Any, storage: Any  # noqa: F811
) -> None:  # fmt: skip
    storage.lock()
    empty = b"<ListVersionsResult><IsTruncated>false</IsTruncated></ListVersionsResult>"
    storage._versions_answer = lambda prefix: (200, {}, empty)
    assert tested(main)[1:] == ("changeable", s3.NOT_LISTED)


@pytest.mark.parametrize("silence", [UNREACHABLE, TOOK_TOO_LONG], ids=["gone", "slow"])
def test_a_break_during_the_test_leaves_the_word_as_it_was(
    main: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, silence: str  # noqa: F811
) -> None:  # fmt: skip
    storage.lock()
    assert tested(main)[1] == "unchangeable"

    def broken(*args: Any) -> None:
        raise StorageError(silence)

    monkeypatch.setattr(s3, "versions", broken)
    assert tested(main)[:2] == (False, "unchangeable")


def test_a_character_number_without_an_end_rests_the_store(sent: Sent, bucket: Locks) -> None:
    fill(bucket, sent)
    real = bucket._list

    def listed(query: dict[str, str]) -> Reply:
        status, headers, body = real(query)
        long = b"ab1&#" + b"1" * 5000 + b";</Key>"
        return status, headers, body.replace(b"ab1</Key>", long)

    bucket._list = listed  # type: ignore[method-assign]
    look()
    assert sent.copy.unseen_why == "no_lock_answer" and store_of(sent).locks_failed_at
