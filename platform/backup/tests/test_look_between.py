"""What can happen between two steps: a copy that fails outside a transaction, a send that ends
after its backup was replaced, and a copy that changes while SHISO looks."""

from typing import Any

import pytest

from backup import looking, send
from backup.models import Backup, BackupCopy
from backup.tests.test_destination_test import destination

from .look_helpers import Restic, Sent, look, restic, sent
from .test_send import (
    Sending,
    _roles,
    admin,
    backed_up,
    names,
    no_waiting,
    one_connection,
    ready,
    recovery_key,
    server,
    stored,
    world,
)

__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "restic", "sent",
    "server", "world",
]  # fixtures  # fmt: skip


@pytest.mark.django_db(transaction=True)
def test_a_copy_that_cannot_be_sent_fails_outside_a_transaction(admin: Any, server: Any) -> None:
    destination(server.env.client)
    backed_up(admin, server)
    Backup.objects.update(state=Backup.State.EXPIRED)
    send.send_copies()
    assert BackupCopy.objects.get().state == "failed"


@pytest.mark.django_db
def test_a_send_that_ends_after_its_backup_was_replaced_keeps_the_row(
    admin: Any, server: Any
) -> None:
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    sending = Sending(BackupCopy.objects.get())  # its start is given while the backup still holds
    Backup.objects.update(state=Backup.State.EXPIRED)
    sending.ends(stored())
    backup = Backup.objects.get()
    assert (backup.state, backup.expires_at) == ("unsure", None)


@pytest.mark.django_db
def test_what_changed_during_a_look_gets_no_result(
    sent: Sent, restic: Restic, monkeypatch: Any
) -> None:
    def held(copy: BackupCopy) -> bool:
        BackupCopy.objects.filter(pk=copy.pk).update(snapshot="c" * 64)
        return False

    monkeypatch.setattr(looking, "_held", held)
    look()
    copy = sent.copy
    assert (copy.state, copy.error, copy.seen_at) == ("stored", "", None)
