"""One copy never stands in the way of another, and no request of a person takes SHISO's own key."""

import subprocess
from io import StringIO
from typing import Any

import pytest
from django.core.management import CommandError, call_command

from backup import send, stores
from backup.models import Backup, BackupCopy
from base.accounts.models import User
from base.audit.models import AuditEvent
from base.tests.runner_helpers import runner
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


def break_the_first(monkeypatch: Any, first: BackupCopy) -> None:
    create = services.create_operation

    def breaks_on_the_first(*args: Any, **kwargs: Any) -> Any:
        if kwargs["arguments"]["destination"] == first.destination_id:
            raise RuntimeError("planted")
        return create(*args, **kwargs)

    monkeypatch.setattr(services, "create_operation", breaks_on_the_first)


def test_a_copy_that_breaks_does_not_stop_the_ones_after_it_and_fails_the_run(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
    monkeypatch: Any,
    caplog: Any,
) -> None:
    first, second = two_waiting(admin, server)
    break_the_first(monkeypatch, first)
    with pytest.raises(CommandError, match=rf"copies {first.pk}$"):
        call_command("send_backups")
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


def test_a_run_with_a_broken_copy_is_no_good_run(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    break_the_first(monkeypatch, two_waiting(admin, server)[0])

    def as_the_process_would(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        try:
            call_command(argv[-1], stdout=StringIO())
        except CommandError as error:
            return subprocess.CompletedProcess(argv, 1, "", f"CommandError: {error}")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", as_the_process_would)
    with pytest.raises(Exception, match="not sent"):
        runner("prune_activities").run_plain_prune("send_backups", False)
    assert AuditEvent.objects.filter(action="schedule.command_failed").count() == 1
    assert runner("runs").last_success("shiso-send-backups") is None


def test_a_copy_that_only_has_to_wait_goes_on_waiting(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    first = two_waiting(admin, server)[0]
    create = services.create_operation
    other = Backup.objects.get()
    other.pk, other.operation, other.name = None, None, "second"
    other.save()
    under_way = send._under_way

    def a_person_is_quicker(copy: BackupCopy) -> bool:
        if under_way(copy):
            return True
        monkeypatch.setattr(send, "_under_way", under_way)
        create(
            admin, action_type=SEND, action_version=1,
            arguments={"backup": other.pk, "destination": copy.destination_id},
            targets=[{"type": "environment", "id": server.env.pk}], idempotency_key="by hand",
        )  # fmt: skip
        return False

    monkeypatch.setattr(send, "_under_way", a_person_is_quicker)
    assert send._send(first) is False
    first.refresh_from_db()
    assert (first.state, first.error, first.operation) == ("waiting", "", None)
