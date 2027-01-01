"""The list of one client's store judges only that client's copies."""

from typing import Any

import pytest

from backup import looking
from backup import restic as program
from backup.models import Backup, BackupCopy, Repository
from backup.tests.test_destination_test import destination

from .look_helpers import Restic, Sent, again, restic, sent
from .night_helpers import first_snapshot, further, listed, next_night, number, seen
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


def test_a_backup_of_a_deleted_environment_is_never_said_to_be_on_its_server(
    seen: Sent, restic: Restic
) -> None:
    Repository.objects.update(environment=None)
    Backup.objects.update(environment=None)
    restic.holds(seen.store, seen.env, snapshots=[])
    next_night()
    assert (seen.copy.state, seen.backup.state) == ("missing", "unsure")


def test_a_look_that_hangs_at_a_missing_copy_is_the_last_one_there_in_this_run(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    second = further(seen, 1)
    where = destination(seen.server.env.client, "Other", folder="other")
    store = store_row(seen.server.env, where, "other")
    other = again(
        BackupCopy, seen.copy, backup=again(Backup, seen.backup, name="b-other", operation=None),
        destination=where, repository=store, snapshot=number(2),
    )  # fmt: skip
    BackupCopy.objects.filter(pk__in=[seen.copy_id, second.pk]).update(state="missing")
    restic.holds(
        seen.store, seen.env, snapshots=[first_snapshot(seen.env), *listed(seen.env, second)]
    )
    restic.holds(store.path, seen.env, snapshots=listed(seen.env, other))
    asked: list[int] = []

    def hangs(copy: BackupCopy) -> bool:
        asked.append(copy.pk)
        raise program.CouldNotLook("unreachable", reached=True, slow=True)

    monkeypatch.setattr(looking, "_held", hangs)
    next_night()
    assert len(asked) == 1
    assert Repository.objects.get(path=store.path).looked_at is not None
