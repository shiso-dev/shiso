"""One copy never stands in the way of another, and no request of a person takes SHISO's own key."""

from typing import Any

import pytest

from backup import send, stores
from backup.models import BackupCopy
from base.accounts.models import User
from fleet.operations import services

from .test_destination_test import Server, destination
from .test_send import (
    SEND,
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

pytestmark = pytest.mark.django_db
__all__ = ["_roles", "names", "one_connection", "world"]  # fixtures
__all__ += ["admin", "no_waiting", "recovery_key", "server"]


def two_waiting(admin: User, server: Server) -> list[BackupCopy]:
    """Two copies, both with a store that has its password: the next run starts them."""
    destination(server.env.client, "One")
    destination(server.env.client, "Two", folder="two")
    backed_up(admin, server)
    send.send_copies()
    stores.make_passwords()
    return list(BackupCopy.objects.order_by("pk"))


def test_a_key_that_a_person_used_does_not_hold_shisos_send_back(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    first, second = two_waiting(admin, server)
    services.create_operation(
        admin, action_type=SEND, action_version=1,
        arguments={"backup": second.backup_id, "destination": second.destination_id},
        targets=[{"type": "environment", "id": server.env.pk}],
        idempotency_key=f"copy:{first.pk}:0",
    )  # fmt: skip
    assert send.send_copies() == 1
    first.refresh_from_db()
    assert (first.state, first.error) == ("waiting", "")
    assert first.operation is not None


def test_a_copy_that_breaks_does_not_stop_the_ones_after_it(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
    monkeypatch: Any,
    caplog: Any,
) -> None:
    first, second = two_waiting(admin, server)
    create = services.create_operation

    def breaks_on_the_first(*args: Any, **kwargs: Any) -> Any:
        if kwargs["arguments"]["destination"] == first.destination_id:
            raise RuntimeError("planted")
        return create(*args, **kwargs)

    monkeypatch.setattr(services, "create_operation", breaks_on_the_first)
    assert send.send_copies() == 1
    second.refresh_from_db()
    assert second.operation is not None
    first.refresh_from_db()
    assert (first.state, first.operation) == ("waiting", None)  # tried again at the next run
    assert f"copy {first.pk}" in caplog.text


def test_a_second_run_leaves_the_copy_that_the_first_one_started(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    stale = two_waiting(admin, server)[0]  # read before the first run started it
    send.send_copies()
    assert send._send(stale) is False
    copy = BackupCopy.objects.get(pk=stale.pk)
    assert (copy.state, copy.error) == ("waiting", "")
    assert copy.operation is not None
