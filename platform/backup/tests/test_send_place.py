"""A send has its server's turn for jobs, and keeps it exactly as long as its job may run."""

from typing import Any

import pytest

from backup.models import BackupCopy
from base.accounts.models import User
from fleet.agents import operation_recovery
from fleet.operations import leases
from fleet.operations.models import Operation, ResourceFence, ResourceLease
from workflows import activities
from workflows.tests.long_job_helpers import tell

from .test_destination_test import Server, destination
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
    world,
)

pytestmark = pytest.mark.django_db
__all__ = ["_roles", "names", "one_connection", "world"]  # fixtures
__all__ += ["admin", "no_waiting", "recovery_key", "server"]


def start_ends(admin: User, server: Server, output: Any, error: str) -> Sending:
    """A send whose start the agent answers with an error, up to the workflow's end."""
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    sending = Sending(BackupCopy.objects.get())
    tell(sending.task, "started")
    tell(sending.task, "failed", output, error)
    operation = str(sending.operation.pk)
    said = activities.run_agent_task(operation, **sending.step)
    activities.finish(operation, said["outcome"], said["reason"])
    sending.operation.refresh_from_db()
    return sending


def held(server: Server) -> bool:
    turn = f"{leases.TURN}{server.host.pk}"
    return ResourceLease.objects.filter(resource=turn, released_at=None).exists()


def test_a_start_that_may_run_keeps_the_turn_until_a_person_closes_it(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    sending = start_ends(admin, server, {"may_run": True}, "unexpected")
    assert sending.operation.state == Operation.State.NEEDS_ATTENTION
    assert held(server)
    operation_recovery.fail_by_hand(admin, sending.operation, "looked at the server")
    assert not held(server)
    assert not ResourceFence.objects.filter(needs_reconciliation=True).exists()
    assert BackupCopy.objects.get().state == "failed"


def test_a_start_that_found_the_job_busy_gives_the_turn_back(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    sending = start_ends(admin, server, {"error": "busy"}, "busy")
    assert sending.operation.state == Operation.State.FAILED
    assert not held(server)
