"""What it costs to ask who is next does not grow with those who wait on other servers."""

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from fleet.agents import steps
from fleet.operations.models import Operation
from workflows.tests.service_control_helpers import host
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import odoo, take
from .test_backup_in_turn import boss as boss
from .test_backup_in_turn import pytestmark
from .test_backup_in_turn import server as server
from .test_backup_in_turn import world as world

__all__ = ["pytestmark"]


def waits(operation: Operation) -> None:
    Operation.objects.filter(pk=operation.pk).update(
        state=Operation.State.RUNNING, turn_asked_at=timezone.now()
    )


def test_those_who_wait_on_another_server_cost_nothing_more(server, boss):
    far = host()
    other = server.world.envs["A1-stg"]
    odoo([other], "far.service", far)

    def add(first: int, last: int) -> None:
        for n in range(first, last):
            waits(take(boss, other, f"far-{n}"))

    def queries() -> int:
        # the newest request again, so that all who wait were approved before it
        Operation.objects.filter(pk=own.pk).update(created_at=timezone.now())
        with CaptureQueriesContext(connection) as seen:
            assert steps.turns_ahead(own) == set()
        return len(seen)

    add(0, 3)
    own = take(boss, server.a, "own")
    assert steps.turns(own)
    Operation.objects.filter(pk=own.pk).update(state=Operation.State.RUNNING)
    few = queries()
    add(3, 30)
    assert queries() == few


def test_one_who_waits_on_the_same_server_is_still_ahead(server, boss):
    first = take(boss, server.b, "k2")
    waits(first)
    second = take(boss, server.a, "k3")
    Operation.objects.filter(pk=second.pk).update(state=Operation.State.RUNNING)
    assert steps.turns_ahead(second) == steps.turns(second) != set()
