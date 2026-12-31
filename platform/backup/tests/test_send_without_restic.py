"""While SHISO has no restic, a finished backup stays on its server and is sent later."""

from typing import Any

import pytest

from backup import send, stores
from backup.models import BackupCopy
from backup.tests.test_destination_test import Server, destination
from backup.tests.test_send import (  # noqa: F401  # fixtures
    _roles,
    admin,
    backed_up,
    names,
    no_waiting,
    one_connection,
    recovery_key,
    server,
    world,
)
from base.accounts.models import User
from fleet.agents import tools

pytestmark = pytest.mark.django_db


def test_a_copy_waits(admin: User, server: Server, monkeypatch: Any) -> None:  # noqa: F811
    destination(server.env.client)
    backed_up(admin, server)
    send.send_copies()  # makes the store
    stores.make_passwords()
    monkeypatch.setattr(tools, "problem", lambda program: "no " + program)
    assert send.send_copies() == 0
    copy = BackupCopy.objects.get()
    assert (copy.state, copy.operation) == ("waiting", None)
    monkeypatch.setattr(tools, "problem", lambda program: "")
    assert send.send_copies() == 1
