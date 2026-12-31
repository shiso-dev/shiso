"""A made-up storage that lists the versions of its files and says the lock of each one, and a
copy that its server called stored on it. What restic finds there is `look_helpers`' to say."""

import datetime as dt
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape

import pytest
from django.utils import timezone

from backup.models import Backup, BackupCopy, Repository
from base.accounts.models import User
from base.backup_storage import keys
from base.tests import backup_storage_helpers as storage_helpers

from .look_helpers import FOLDER, Restic, Sent, again, send_one, snapshot
from .test_destination_test import Server
from .test_send import SNAPSHOT

DAY = dt.timedelta(days=1)
FILES = ("config", "keys/k1", "index/i1", "data/ab/ab1", "snapshots/s1")  # of a store with one
SECOND = "b" * 64  # the snapshot of a second backup in the same store


@dataclass
class File:
    """One version of one file."""

    id: str
    modified: dt.datetime
    until: dt.datetime
    mode: str
    marker: bool


class Locks(storage_helpers.Storage):
    """A bucket that says it locks; what each file really has, the file says."""

    def __init__(self) -> None:
        super().__init__()
        self.lock("COMPLIANCE", 125)
        self.files: dict[str, list[File]] = {}  # the newest last
        self.lists: list[str] = []  # the prefix of each request for a list
        self.heads: list[str] = []  # the file of each question about a lock
        self.page = 1000  # at most so many versions in one answer
        self.padding = 0  # bytes added to each list
        self.cut = False  # every list but the first page fails
        self.refuses_lists = self.refuses_heads = self.lists_nothing = False
        self.heads_left: int | None = None  # after so many, a question about a lock fails
        self.counting = threading.Lock()
        self.made = 0

    def put(
        self, key: str, *, modified: dt.datetime | None = None, until: dt.datetime | None = None,
        mode: str = "COMPLIANCE", marker: bool = False,
    ) -> None:  # fmt: skip
        self.made += 1
        modified = (modified or timezone.now()).replace(microsecond=0)
        self.files.setdefault(key, []).append(
            File(f"v{self.made:06}", modified, until or modified + 125 * DAY, mode, marker)
        )

    def answer(
        self, method: str, path: str, headers: Any, data: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        parts = urlsplit(path)
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        key = unquote(parts.path).lstrip("/").partition("/")[2]
        if method == "GET" and "versions" in query:
            return self._list(query)
        if method == "HEAD":
            return self._head(key, query.get("versionId", ""))
        return super().answer(method, path, headers, data)

    def _list(self, query: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        prefix = query.get("prefix", "")
        self.lists.append(prefix)
        after = (query.get("key-marker", ""), query.get("version-id-marker", ""))
        if self.refuses_lists or (self.cut and after[0]):
            return 403, {}, b"<Error><Code>AccessDenied</Code></Error>"
        rows = [
            (key, one, one is found[-1])
            for key, found in sorted(self.files.items())
            if key.startswith(prefix) and not self.lists_nothing
            for one in reversed(found)
        ]
        if after[0]:
            seen = [at for at, row in enumerate(rows) if (row[0], row[1].id) == after]
            rows = rows[seen[0] + 1 :] if seen else [r for r in rows if r[0] > after[0]]
        size = min(int(query.get("max-keys") or 1000), self.page)
        page, more = rows[:size], len(rows) > size

        def name(key: str) -> str:
            return escape(quote(key) if query.get("encoding-type") == "url" else key)

        text = f"<IsTruncated>{str(more).lower()}</IsTruncated>"
        if more:
            text += f"<NextKeyMarker>{name(page[-1][0])}</NextKeyMarker>"
            text += f"<NextVersionIdMarker>{page[-1][1].id}</NextVersionIdMarker>"
        for key, one, latest in page:
            tag = "DeleteMarker" if one.marker else "Version"
            text += (
                f"<{tag}><Key>{name(key)}</Key><VersionId>{one.id}</VersionId>"
                f"<IsLatest>{str(latest).lower()}</IsLatest>"
                f"<LastModified>{one.modified:%Y-%m-%dT%H:%M:%S}.000Z</LastModified></{tag}>"
            )
        text += f"<!--{'x' * self.padding}-->"
        space = "http://s3.amazonaws.com/doc/2006-03-01/"
        return 200, {}, f'<ListVersionsResult xmlns="{space}">{text}</ListVersionsResult>'.encode()

    def _head(self, key: str, version: str) -> tuple[int, dict[str, str], bytes]:
        self.heads.append(key)
        if self.refuses_heads:
            return 403, {}, b""
        with self.counting:
            if self.heads_left is not None:
                if self.heads_left <= 0:
                    return 500, {}, b""
                self.heads_left -= 1
        found = [one for one in self.files.get(key, []) if version in ("", one.id)]
        if not found or found[-1].marker:
            return 404, {}, b""
        one = found[-1]
        headers = {"x-amz-version-id": one.id}
        if one.mode:
            headers["x-amz-object-lock-mode"] = one.mode
            headers["x-amz-object-lock-retain-until-date"] = f"{one.until:%Y-%m-%dT%H:%M:%S}.000Z"
        return 200, headers, b""


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Locks:
    """The storage at `storage_helpers.NAME`, as `Locks`. The test module imports `storage`."""
    monkeypatch.setattr(storage_helpers, "Storage", Locks)
    # a connection stays open for the next request, as at a real storage
    monkeypatch.setattr(BaseHTTPRequestHandler, "protocol_version", "HTTP/1.1")
    found: Locks = request.getfixturevalue("storage")
    return found


def send_to(admin: User, server: Server, restic: Restic, *, locked: bool = True) -> Sent:
    """One copy that SHISO has not looked at, on a destination at the made-up storage, which holds
    the backup. `locked`: the destination is proven unchangeable, so the store is one month's."""
    sent = send_one(
        admin, server, endpoint=f"https://{storage_helpers.NAME}",
        protection="unchangeable" if locked else "changeable", protection_seen_at=timezone.now(),
    )  # fmt: skip
    restic.holds(sent.store, sent.env)
    return sent


def root(sent: Sent) -> str:
    """Where the files of the copy's store lie in the bucket."""
    where = sent.copy.destination
    return keys.in_folder(where, sent.store) + "/"


def fill(bucket: Locks, sent: Sent, **each: Any) -> None:
    """The files of a store with one backup, all locked, written before the copy ended."""
    start = timezone.now() - dt.timedelta(hours=1)
    for at, name in enumerate(FILES):
        bucket.put(root(sent) + name, **{"modified": start + dt.timedelta(seconds=at)} | each)


def second_copy(sent: Sent, restic: Restic) -> BackupCopy:
    """A later backup of the same database in the same store, which its server called stored."""
    name = "20270101T000000Z-secondone"
    backup = again(
        Backup, sent.backup, name=name, step_id="step-2", state="captured",
        received_at=timezone.now(),
    )  # fmt: skip
    first = sent.copy
    copy = BackupCopy.objects.create(
        backup=backup, destination=first.destination, repository=first.repository,
        state="stored", snapshot=SECOND, checked_at=timezone.now(),
    )  # fmt: skip
    other = snapshot(sent.env, id=SECOND, tags=[name], paths=[FOLDER])
    assert SNAPSHOT != SECOND
    restic.holds(sent.store, sent.env, snapshots=[snapshot(sent.env), other])
    return copy


def rested() -> None:
    """The hour after a failed look has passed."""
    Repository.objects.update(locks_failed_at=timezone.now() - dt.timedelta(minutes=61))


def counts(copy: BackupCopy) -> bool:
    """Of one copy and of many: the property and the `Q` say the same."""
    row = BackupCopy.objects.get(pk=copy.pk)
    assert BackupCopy.objects.filter(BackupCopy.counting(), pk=row.pk).exists() is row.counts
    return row.counts


def store_of(sent: Sent) -> Any:
    return Repository.objects.get(path=sent.store)


def closed(sent: Sent) -> bool:
    """Whether the copy's store takes nothing new."""
    return getattr(store_of(sent), "closed_at", None) is not None
