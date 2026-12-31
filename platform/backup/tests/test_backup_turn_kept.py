"""A job that is started holds its turn as long as its service."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from fleet.operations import leases
from fleet.operations.models import Operation, ResourceLease
from fleet.tests.agents_helpers import make_operation
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import begin, start, take
from .test_backup_in_turn import boss as boss
from .test_backup_in_turn import held, pytestmark, turn
from .test_backup_in_turn import server as server
from .test_backup_in_turn import world as world

__all__ = ["pytestmark"]


def turn_ends(server: Any, operation: Operation) -> datetime:
    rows = ResourceLease.objects.filter(operation=operation, released_at=None)
    return rows.get(resource=turn(server)).expires_at


def test_the_start_of_a_step_renews_the_turn(server, boss):
    operation = take(boss, server.a)
    step = begin(operation)[0]
    soon = timezone.now() + timedelta(minutes=20)
    ResourceLease.objects.filter(operation=operation).update(expires_at=soon)
    start(operation, step)
    assert turn_ends(server, operation) > soon + timedelta(hours=5)


def test_a_step_whose_turn_somebody_else_has_does_not_start(server, boss):
    operation = take(boss, server.a)
    step = begin(operation)[0]
    leases.release(operation, [turn(server)])
    leases.acquire(make_operation(), [turn(server)], timedelta(hours=1))
    with pytest.raises((leases.LeaseConflict, ApplicationError)):
        start(operation, step)
    assert turn(server) not in held(operation)


def test_a_taken_service_is_named_without_the_turn(server, boss):
    first = take(boss, server.a)
    begin(first)
    second = take(boss, server.a, "k2")
    with pytest.raises(ApplicationError) as refused:
        begin(second)
    assert f"service:{server.on.pk}.one.service" in str(refused.value)
    assert turn(server) not in str(refused.value)
