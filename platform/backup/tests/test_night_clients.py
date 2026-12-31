"""The list of one client's store judges only that client's copies."""

from typing import Any

import pytest

from backup.models import Backup, BackupCopy, Repository
from backup.tests.test_destination_test import destination

from .look_helpers import Restic, Sent, again, restic, sent
from .night_helpers import first_snapshot, listed, next_night, number, seen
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
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "restic", "seen",
    "sent", "server", "world",
]  # fixtures  # fmt: skip


def test_each_clients_copies_follow_only_the_list_of_their_own_store(
    seen: Sent, restic: Restic, world: Any
) -> None:
    env = world.envs["B1-prod"]
    where = destination(world.b, "Theirs", folder="theirs")
    store = store_row(env, where, "theirs")
    of_b = again(Backup, seen.backup, name="of-b", operation=None, database=None, environment=env)
    theirs = again(
        BackupCopy, seen.copy, backup=of_b, destination=where, repository=store,
        snapshot=number(1),
    )  # fmt: skip
    # a copy of the first client that points at the other's store is not judged by it
    of_a = again(Backup, seen.backup, name="of-a", operation=None, database=None)
    astray = again(
        BackupCopy, seen.copy, backup=of_a, repository=store, snapshot=number(2)
    )  # fmt: skip
    restic.holds(store.path, env.pk, snapshots=[])
    held = [first_snapshot(seen.env), *listed(seen.env, astray)]
    restic.holds(seen.store, seen.env, snapshots=held)
    next_night()
    states = dict(BackupCopy.objects.values_list("pk", "state"))
    assert states == {seen.copy_id: "stored", theirs.pk: "missing", astray.pk: "stored"}
    assert seen.copy.unseen_since is None


def test_a_new_copy_that_gets_no_answer_does_not_keep_the_stores_unlisted(
    seen: Sent, restic: Restic, world: Any
) -> None:
    env = world.envs["B1-prod"]
    where = seen.copy.destination
    store = store_row(env, where, "theirs")
    of_b = again(Backup, seen.backup, name="of-b", operation=None, database=None, environment=env)
    again(
        BackupCopy, seen.copy, backup=of_b, repository=store, seen_at=None, look_tried_at=None,
        snapshot=number(1),
    )  # fmt: skip
    restic.holds(store.path, env.pk, exit=1)
    next_night()
    assert Repository.objects.get(path=seen.store).looked_at is not None
