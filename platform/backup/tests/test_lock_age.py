"""A whole look at the locks counts only for `base.unchangeable_unseen_days`: a store that cannot be
looked at any more does not let its copies count for ever."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from backup import locks
from backup.models import Backup
from base.tests.backup_storage_helpers import storage  # noqa: F401

from .lock_helpers import Locks, bucket, counts
from .look_helpers import Sent, look, restic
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
DAYS = 7  # the setting's default


def test_an_old_look_at_the_locks_counts_no_longer_until_a_look_succeeds(
    sent: Sent, bucket: Locks, monkeypatch: Any
) -> None:
    real, gone_by = timezone.now, [timedelta()]
    monkeypatch.setattr(timezone, "now", lambda: real() + gone_by[0])
    bucket.refuses_lists = True

    gone_by[0] = timedelta(days=DAYS - 1)
    look()
    assert counts(sent.copy)

    gone_by[0] = timedelta(days=DAYS + 1)
    assert not counts(sent.copy)  # by the rule itself, before any run has said a word
    look()
    assert (counts(sent.copy), sent.copy.unseen_why) == (False, "lock_look_old")
    assert sent.backup.state != Backup.State.LOST

    bucket.refuses_lists = False
    gone_by[0] += locks.REST * 2
    look()
    assert (counts(sent.copy), sent.copy.unseen_why) == (True, "")


def test_the_locks_before_the_copies_begin_within_half_of_their_share(
    sent: Sent, monkeypatch: Any
) -> None:
    begun_until: list[float] = []
    real = locks.look_at_locks
    clock(monkeypatch)  # the run begins at 0

    def noted(left_out: set[int], end: float, last: float | None = None) -> list[str]:
        begun_until.append(end)
        return real(left_out, end, last)

    monkeypatch.setattr(locks, "look_at_locks", noted)
    look()
    assert begun_until[0] <= locks.FIRST_SECONDS / 2
