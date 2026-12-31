"""The nightly run cut short: a look that never began, a process that dies between two writes and a
database that fails while results are written."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.management import CommandError
from django.db.models import QuerySet
from django.utils import timezone

from backup import looking, night, send
from backup import restic as program
from backup.models import Backup, BackupCopy, Repository

from .look_helpers import Restic, Sent, again, look
from .night_helpers import age, first_snapshot, further, listed, next_night, number
from .test_look import store_row
from .test_night_review import clock, restic, seen, sent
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


def two_stores_show_again(seen: Sent, restic: Restic, world: Any) -> datetime:
    """Two due stores of one destination, each with a missing copy that its list shows again; when
    both were last listed."""
    env = world.envs["A1-stg"]
    store = store_row(env, seen.copy.destination, "staging")
    backup = again(
        Backup, seen.backup, name="of-staging", operation=None, database=None, environment=env
    )
    other = again(BackupCopy, seen.copy, backup=backup, repository=store, snapshot=number(1))
    BackupCopy.objects.update(state="missing")
    restic.holds(seen.store, seen.env)
    restic.holds(store.path, env.pk, snapshots=listed(env.pk, other))
    age()
    before = timezone.now() - timedelta(hours=25)
    Repository.objects.update(looked_at=before, look_tried_at=None)
    return before


def still_due(looked: list[int]) -> set[datetime | None]:
    """`looked_at` of the stores that no look began in."""
    began = BackupCopy.objects.filter(pk__in=looked).values("repository")
    others = Repository.objects.exclude(pk__in=began)
    return set(others.values_list("looked_at", flat=True))


@pytest.mark.parametrize("why", ["the run is over", "the destination is left out"])
def test_a_store_whose_look_never_began_stays_due(
    seen: Sent, restic: Restic, world: Any, monkeypatch: Any, why: str
) -> None:
    before = two_stores_show_again(seen, restic, world)
    now = clock(monkeypatch)
    looked: list[int] = []

    def held(copy: BackupCopy) -> bool:
        looked.append(copy.pk)
        if why == "the run is over":
            now[0] += 10**6
            return True
        raise program.CouldNotLook("unreachable")

    monkeypatch.setattr(looking, "_held", held)
    look()
    assert len(looked) == 1
    assert still_due(looked) == {before}


def test_a_job_of_looks_that_began_none_leaves_its_store_due(
    seen: Sent, restic: Restic, world: Any, monkeypatch: Any
) -> None:
    before = two_stores_show_again(seen, restic, world)
    monkeypatch.setattr(night, "_look_again", lambda copies, end: [])
    look()
    assert still_due([]) == {before}


def test_the_first_no_store_is_written_whole_or_not_at_all(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    real = QuerySet.update

    def dies(rows: Any, **values: Any) -> int:
        if {"look_tried_at", "no_store_since"} & set(values):
            raise SystemExit("the process is killed here")
        return real(rows, **values)

    copies = night._copies(Repository.objects.get())
    monkeypatch.setattr(QuerySet, "update", dies)
    with pytest.raises(SystemExit):
        night._no_store(Repository.objects.get(), copies)
    assert seen.copy.unseen_why == ""


def test_results_that_cannot_be_written_mark_only_what_is_still_missing(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    other = further(seen, 1)
    BackupCopy.objects.update(state="missing")
    restic.holds(
        seen.store, seen.env, snapshots=[first_snapshot(seen.env), *listed(seen.env, other)]
    )
    monkeypatch.setattr(looking, "_held", lambda copy: True)
    real, written = send.kept_again, list[int]()

    def fails_the_second_time(copy: BackupCopy) -> None:
        if written:
            raise ValueError("made up")
        written.append(copy.pk)
        real(copy)

    monkeypatch.setattr(send, "kept_again", fails_the_second_time)
    with pytest.raises(CommandError):
        next_night()
    found = BackupCopy.objects.get(pk=written[0])
    assert (found.state, found.unseen_why, found.unseen_since) == ("stored", "", None)
    assert BackupCopy.objects.get(state="missing").unseen_why == "unreachable"
