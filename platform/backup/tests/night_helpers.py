"""The nightly look: a copy that SHISO has seen, further copies in the same store, and a day that
goes by."""

from datetime import timedelta
from typing import Any

import pytest
from django.db.models import F
from django.utils import timezone

from backup.models import Backup, BackupCopy, Repository

from .look_helpers import Restic, Sent, again, look, snapshot
from .test_send import SNAPSHOT

DAY = timedelta(hours=25)


def has_looked_at() -> bool:
    return any(field.name == "looked_at" for field in Repository._meta.get_fields())


def age() -> None:
    """A day goes by: everything that says when SHISO last looked is a day older."""
    if has_looked_at():
        Repository.objects.update(**{"looked_at": F("looked_at") - DAY})
        Repository.objects.update(no_store_since=F("no_store_since") - DAY)
    BackupCopy.objects.update(seen_at=F("seen_at") - DAY, look_tried_at=F("look_tried_at") - DAY)


def next_night() -> str:
    age()
    return look()


@pytest.fixture
def seen(sent: Sent, restic: Restic) -> Sent:
    """One copy that SHISO saw, so its backup is usable."""
    restic.holds(sent.store, sent.env)
    look()
    assert sent.copy.seen_at and sent.backup.state == "usable"
    return sent


def number(n: int) -> str:
    return f"{n:064x}"


def further(sent: Sent, n: int, **copy: Any) -> BackupCopy:
    """A further backup with a seen copy in the same store, under its own snapshot number."""
    first = sent.backup
    backup = again(Backup, first, name=f"20990101T000000Z-{n}", operation=None, database=None)
    values = {
        "backup": backup, "destination": sent.copy.destination,
        "repository": sent.copy.repository, "state": "stored", "snapshot": number(n),
        "checked_at": timezone.now(), "seen_at": timezone.now() - DAY,
    } | copy  # fmt: skip
    return BackupCopy.objects.create(**values)


def listed(env: int, *copies: BackupCopy) -> list[dict[str, Any]]:
    """The snapshots of these copies, as restic lists them."""
    return [
        snapshot(env, id=c.snapshot, short_id=c.snapshot[:8], tags=[c.backup.name]) for c in copies
    ]


def first_snapshot(env: int) -> dict[str, Any]:
    return snapshot(env, id=SNAPSHOT)


def lists(restic: Restic) -> list[list[str]]:
    """The arguments of each time restic was asked for a list."""
    return [run["argv"] for run in restic.runs() if "snapshots" in run["argv"]]
