"""Which copy counts, what only a counting copy does for its backup, what a later run leaves of a
backup whose copy may still arrive, and which store stays for a copy that is on its way."""

import itertools
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from backup import send, services, stores, texts
from backup.models import Backup, BackupCopy, Repository
from backup.tests.test_destination_test import destination
from base.accounts.retention import prune_expired_rows
from base.backup_storage.models import Destination
from base.tests.authority_helpers import api_as

from .backup_helpers import NAME
from .look_helpers import again
from .test_send import (
    SNAPSHOT,
    Sending,
    _roles,
    admin,
    backed_up,
    broke,
    names,
    no_waiting,
    one_connection,
    ready,
    recovery_key,
    server,
    stored,
    world,
)

pytestmark = pytest.mark.django_db
__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "server", "world",
]  # fixtures  # fmt: skip
CHANGEABLE, UNCHANGEABLE = "changeable", "unchangeable"
FOLDER = {"kind": "local", "folder": "/srv/copies", "endpoint": "", "bucket": ""}
AS_SAID = "Stored, as its server says. SHISO has not seen it yet."


def api(admin: Any, backup: Backup) -> Any:
    return api_as(admin).get(f"/api/v1/models/backup.backup/{backup.pk}").data


def locked(month: bool = True) -> dict[str, Any]:
    word = UNCHANGEABLE if month else CHANGEABLE
    return {"protection": word, "protection_seen_at": timezone.now()}


# one definition, as a property and as a query ---------------------------------------------------

# (kind, seen, unseen since, period, shared, its store known) of a stored copy that counts
COUNTING = {
    ("local", False, False, "all", False, True),
    ("local", True, False, "all", False, True),
    ("s3", True, False, "all", False, True),
}


def test_counts_as_a_property_and_as_a_query(admin: Any, server: Any, world: Any) -> None:
    backup = backed_up(admin, server)
    places, shelves = {}, {}
    for kind, shared in itertools.product(("local", "s3"), (False, True)):
        owner = None if shared else world.a
        where = destination(owner, f"{kind}{shared}", **(FOLDER if kind == "local" else {}))
        places[kind, shared] = where
        for period in ("all", "2026-12"):
            shelves[kind, shared, period] = Repository.objects.create(
                environment=server.env, destination=where, key="k", period=period,
                path=f"shiso-test/{kind}{shared}{period}",
            )  # fmt: skip
    copy = BackupCopy.objects.create(backup=backup, destination=places["s3", False])
    rows = BackupCopy.objects.filter(pk=copy.pk)
    every = itertools.product(
        BackupCopy.State.values, ("local", "s3"), (False, True), (False, True),
        ("all", "2026-12"), (False, True), (False, True),
    )  # fmt: skip
    wrong = []
    for n, (state, kind, seen, unseen, period, shared, known) in enumerate(every):
        rows.update(
            state=state, snapshot=SNAPSHOT, checked_at=timezone.now(),
            destination=places[kind, shared],
            repository=shelves[kind, shared, period] if known else None,
            seen_at=timezone.now() if seen else None,
            unseen_since=timezone.now() if unseen else None,
            unseen_why="unreachable" if unseen else "",
        )  # fmt: skip
        # the destination's protection of today decides nothing
        Destination.objects.update(protection=(CHANGEABLE, UNCHANGEABLE)[n // 3 % 2])
        case = (kind, seen, unseen, period, shared, known)
        wanted = state == "stored" and case in COUNTING
        found = rows.get().counts, rows.filter(BackupCopy.counting()).exists()
        if found != (wanted, wanted):
            wrong.append((state, *case, found))
    assert wrong == []


# only a counting copy makes a backup usable -----------------------------------------------------


@pytest.mark.parametrize(
    ("where", "state", "owner"),
    [
        ({}, "captured", "own"),
        (FOLDER, "usable", "own"),
        ("locked", "captured", "own"),
        ("locked", "captured", "shared"),
    ],
    ids=["s3 not yet seen", "folder", "locked, its own", "locked, shared"],
)
def test_what_the_servers_word_stored_is_worth(
    admin: Any, server: Any, where: Any, state: str, owner: str
) -> None:
    values = locked() if where == "locked" else where
    destination(server.env.client if owner == "own" else None, **values)
    backed_up(admin, server)
    ready()
    Sending(BackupCopy.objects.get()).ends(stored())
    backup, copy = Backup.objects.get(), BackupCopy.objects.get()
    assert (copy.state, backup.state) == ("stored", state)
    seen = api(admin, backup)
    assert seen["server_copy_removable"] is False  # SHISO saw none of them
    if where == {}:
        assert seen["copies"][0]["text"] == AS_SAID
    assert copy.counts is (state == "usable")


@pytest.mark.parametrize(
    ("period", "shared", "removable"),
    [("all", False, True), ("2026-12", False, False), ("all", True, False)],
    ids=["its own store", "a month's store", "shared"],
)
def test_the_server_copy_is_removable_only_for_a_seen_copy_that_counts(
    admin: Any, server: Any, period: str, shared: bool, removable: bool
) -> None:
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    Sending(BackupCopy.objects.get()).ends(stored())
    if shared:
        Destination.objects.update(client=None, **locked())
    Repository.objects.update(period=period)
    BackupCopy.objects.update(seen_at=timezone.now())
    assert api(admin, Backup.objects.get())["server_copy_removable"] is removable


# a later run, and a copy that may still arrive --------------------------------------------------


def newer_than(old: Backup) -> Backup:
    assert old.started_at
    row: Backup = again(
        Backup, old, name="20990101T000000Z-newer", operation=None, state="captured",
        complete=True, started_at=old.started_at + timedelta(hours=1),
    )  # fmt: skip
    return row


@pytest.mark.parametrize(
    ("copy", "left"),
    [
        ("stored", "unsure"),
        ("sending", "unsure"),
        ("unheard", "unsure"),
        ("waiting", "expired"),
        ("failed", "expired"),
        (None, "expired"),
    ],
)
def test_what_a_newer_complete_backup_leaves_of_the_older_one(
    admin: Any, server: Any, copy: str | None, left: str
) -> None:
    where = destination(server.env.client)
    old = backed_up(admin, server)
    BackupCopy.objects.all().delete()
    if copy:
        BackupCopy.objects.create(
            backup=old, destination=where, state=copy, snapshot=SNAPSHOT,
            checked_at=timezone.now(),
        )  # fmt: skip
    services._judge(newer_than(old))
    old.refresh_from_db()
    assert old.state == left
    assert (old.expires_at is None) is (left == "unsure")


def test_a_replaced_backup_is_judged_again_when_its_copy_fails(admin: Any, server: Any) -> None:
    destination(server.env.client)
    old = backed_up(admin, server)
    ready()
    newer_than(old)  # its end is known; nobody has judged since
    Sending(BackupCopy.objects.get()).ends(broke("restic_failed"))
    old = Backup.objects.get(name=NAME)
    assert BackupCopy.objects.get(backup=old).state == "failed"
    assert old.state == "expired" and old.expires_at


# stores -----------------------------------------------------------------------------------------


def waiting_in_a_month_store(admin: Any, server: Any) -> tuple[BackupCopy, Repository]:
    destination(server.env.client, **locked())
    backed_up(admin, server)
    ready()
    copy = BackupCopy.objects.get()
    assert copy.operation
    # in the last week of a month the next month's store is made too
    return copy, Repository.objects.get(period=f"{timezone.now():%Y-%m}")


@pytest.mark.parametrize("state", ["waiting", "sending"])
def test_a_store_a_copy_is_on_its_way_to_outlasts_the_month(
    admin: Any, server: Any, state: str
) -> None:
    copy, store = waiting_in_a_month_store(admin, server)
    assert copy.repository_id == store.pk
    BackupCopy.objects.update(state=state)
    stores.make_passwords(now=timezone.now() + timedelta(days=40))
    store.refresh_from_db()
    assert store.expires_at is None
    assert stores.password_of(server.env, store.pk)


def test_a_store_with_only_failed_copies_still_goes(admin: Any, server: Any) -> None:
    copy, store = waiting_in_a_month_store(admin, server)
    assert copy.repository_id == store.pk
    send._fail(copy, "restic_failed")
    later = timezone.now() + timedelta(days=40)
    stores.make_passwords(now=later)
    store.refresh_from_db()
    assert store.expires_at
    prune_expired_rows(1, now=later + timedelta(days=400))
    assert not Repository.objects.filter(pk=store.pk).exists()
    assert BackupCopy.objects.filter(pk=copy.pk).exists()


def test_a_seen_copy_says_that_it_was_read_back(admin: Any, server: Any) -> None:
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    Sending(BackupCopy.objects.get()).ends(stored())
    BackupCopy.objects.update(seen_at=timezone.now())
    assert api(admin, Backup.objects.get())["copies"][0]["text"] == texts.STORED
