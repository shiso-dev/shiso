"""A store with a file that has no lock takes nothing new: the next backup begins another one, with
its own password, and no server is given the closed one's."""

from typing import Any

import pytest
from django.utils import timezone

from backup import stores
from backup.models import Backup, BackupCopy, Repository
from base.backup_storage.models import Destination
from base.tests.backup_storage_helpers import storage  # noqa: F401
from base.vault import services as vault

from .lock_helpers import Locks, bucket, closed, fill, root, send_to, store_of
from .look_helpers import Restic, Sent, again, look, restic
from .test_send import (
    Sending,
    _roles,
    admin,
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


def close(sent: Sent, bucket: Locks) -> Any:
    """A look that finds a file without a lock; the store, which it closed."""
    fill(bucket, sent)
    bucket.put(root(sent) + "data/cd/cd1", mode="")
    look()
    assert closed(sent)
    return store_of(sent)


def waiting_copy(sent: Sent) -> BackupCopy:
    """A later backup that is to be sent to the same destination."""
    backup = again(
        Backup, sent.backup, name="20270101T000000Z-secondone", step_id="step-2",
        state="captured", received_at=timezone.now(),
    )  # fmt: skip
    return BackupCopy.objects.create(backup=backup, destination=sent.copy.destination)


@pytest.mark.parametrize("proven_again", [False, True], ids=["changeable now", "same month"])
def test_the_next_backup_goes_to_a_new_store(
    sent: Sent, server: Any, bucket: Locks, proven_again: bool  # noqa: F811
) -> None:  # fmt: skip
    old = close(sent, bucket)
    old_password = vault.get(old.secret_name)
    if proven_again:
        Destination.objects.filter(pk=old.destination_id).update(
            protection="unchangeable", protection_seen_at=timezone.now()
        )
    copy = waiting_copy(sent)
    ready()
    sending = Sending(copy)
    new: Any = Repository.objects.get(path=sending.task.args["store"])
    assert new.pk != old.pk and new.closed_at is None
    if proven_again:
        assert (new.period, new.path) == (old.period, f"{old.path}-2")
    else:
        assert new.period == "all"
    assert sending.task.args["new"] is True
    given = server.secrets(sending.task).json()["values"]["STORE_PASSWORD"]
    assert given == vault.get(new.secret_name) != old_password
    assert stores.store_for(server.env, new.destination).pk == new.pk  # type: ignore[union-attr]
    # nothing is deleted: the closed store keeps its password and needs its recovery key
    assert vault.get(old.secret_name) == old_password
    Repository.objects.exclude(pk=old.pk).update(given_at=None)  # only the closed one needs it
    assert old.key in stores.needed_keys()
    assert Repository.objects.filter(pk=old.pk, expires_at=None).exists()


@pytest.mark.parametrize("closes", [False, True], ids=["still open", "closed meanwhile"])
def test_a_send_that_was_planned_before_is_not_given_the_closed_stores_password(
    sent: Sent, server: Any, bucket: Locks, closes: bool  # noqa: F811
) -> None:  # fmt: skip
    copy = waiting_copy(sent)
    ready()
    sending = Sending(copy)
    assert sending.task.args["store"] == sent.store
    if closes:
        close(sent, bucket)
    given = server.secrets(sending.task).json().get("values") or {}
    assert ("STORE_PASSWORD" in given) is not closes


def test_a_closed_store_without_a_month_is_followed_by_a_second_one(
    admin: Any,  # noqa: F811
    server: Any,  # noqa: F811
    restic: Restic,  # noqa: F811
    bucket: Locks,  # noqa: F811
) -> None:
    sent = send_to(admin, server, restic, locked=False)
    old = store_of(sent)
    assert old.period == "all"
    assert hasattr(old, "closed_at")
    changes: dict[str, Any] = {"closed_at": timezone.now()}
    Repository.objects.filter(pk=old.pk).update(**changes)
    new = stores.store_for(server.env, old.destination)
    assert new is not None and new.pk != old.pk
    assert (new.period, new.path) == ("all", f"{old.path}-2")
