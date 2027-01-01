"""A copy that SHISO never saw keeps no backup usable, and one that it saw once keeps its record
when a person sends it again and that send does not succeed."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from backup import send, stores
from backup import services as backups
from backup.models import BackupCopy, Repository
from backup.tests.test_destination_test import destination
from base.accounts.retention import prune_expired_rows
from fleet.operations import decisions
from fleet.operations import services as operations

from .look_helpers import Restic, Sent, again, restic, sent
from .night_helpers import next_night, seen
from .test_look import store_row
from .test_night import gone, newer
from .test_send import (
    Sending,
    _roles,
    admin,
    broke,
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


def test_a_copy_that_was_never_seen_keeps_no_backup_usable(seen: Sent, restic: Restic) -> None:
    other = destination(seen.server.env.client, "Other", folder="other")
    store = store_row(seen.server.env, other, "other")
    again(
        BackupCopy, seen.copy, destination=other, repository=store, seen_at=None,
        look_tried_at=None,
    )  # fmt: skip
    restic.holds(store.path, seen.env, exit=1)
    gone(seen, restic)
    next_night()
    assert (seen.copy.state, seen.backup.state) == ("missing", "captured")


# sent again ---------------------------------------------------------------------------------------


def missing(seen: Sent, restic: Restic) -> int:
    """The copy is missing and new backups go to another store by now; its own store."""
    gone(seen, restic)
    next_night()
    assert seen.copy.state == "missing"
    old = seen.copy.repository_id
    assert old is not None
    Repository.objects.filter(pk=old).update(period="2000-01", path="shiso-test/old")
    stores.store_for(seen.server.env, seen.copy.destination)
    stores.make_passwords()
    return old


def send_again(seen: Sent) -> None:
    operations.create_operation(
        seen.admin, action_type=send.SEND, action_version=1, idempotency_key="again",
        arguments={"backup": seen.backup.pk, "destination": seen.copy.destination_id},
        targets=[{"type": "environment", "id": seen.env}],
    )  # fmt: skip
    assert seen.copy.state == "waiting"


def ends_with(seen: Sent, how: str) -> None:
    operation = seen.copy.operation
    assert operation is not None
    if how == "failed":
        Sending(seen.copy).ends(broke("storage"))
    elif how == "canceled":
        decisions.cancel(seen.admin, operation, "not now")
    else:  # the server never answers, and a person closes it
        S = operation.State
        for state in (S.RUNNING, S.NEEDS_ATTENTION):
            operation = operations.transition(operation, state, seen.admin)
        assert seen.copy.state == "unheard"
        operations.transition(operation, S.FAILED, seen.admin)


@pytest.mark.parametrize("how", ["failed", "canceled", "never answered"])
def test_a_missing_copy_whose_send_does_not_succeed_stays_missing_in_its_store(
    seen: Sent, restic: Restic, how: str
) -> None:
    old = missing(seen, restic)
    send_again(seen)
    ends_with(seen, how)
    copy = seen.copy
    assert (copy.state, copy.repository_id, copy.error) == ("missing", old, "")


def test_one_that_cannot_be_started_again_stays_missing(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    old = missing(seen, restic)
    send_again(seen)
    Sending(seen.copy).ends(broke("restic_missing"))  # tried again by itself
    BackupCopy.objects.update(retry_at=timezone.now())

    def refused(*args: Any, **kwargs: Any) -> None:
        raise ValidationError("made up")

    monkeypatch.setattr(operations, "create_operation", refused)
    send.send_copies()
    copy = seen.copy
    assert (copy.state, copy.repository_id) == ("missing", old)


def test_the_record_stays_when_a_later_run_ends_during_the_send(seen: Sent, restic: Restic) -> None:
    missing(seen, restic)
    send_again(seen)
    later = newer(seen)
    with transaction.atomic():
        backups._judge(later)
    ends_with(seen, "canceled")  # a lost backup gets no new plan
    prune_expired_rows(0, now=timezone.now() + timedelta(days=1000))
    assert BackupCopy.objects.filter(pk=seen.copy_id, state="missing").exists()
    assert (seen.backup.state, seen.backup.expires_at) == ("lost", None)


def test_the_store_that_a_missing_copy_is_sent_to_is_not_let_go(seen: Sent, restic: Restic) -> None:
    old = missing(seen, restic)
    new = Repository.objects.exclude(pk=old).get()
    send_again(seen)
    # the month turns while the send waits for its turn: no server was given the new store yet
    Repository.objects.filter(pk=new.pk).update(period="2000-02", given_at=None)
    stores.make_passwords()
    assert Repository.objects.get(pk=new.pk).expires_at is None
