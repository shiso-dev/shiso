"""Who is next on a server: the operation that was approved first among those that wait for it."""

from datetime import timedelta
from typing import Any

from django.utils import timezone

from fleet.operations import decisions, leases, services
from fleet.operations.models import Approval, Operation
from fleet.tests.agents_helpers import make_operation
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import begin, end, finished, start, take
from .test_backup_in_turn import (
    WAIT,
    ask,
    close,
    held,
    pytestmark,
    shown,
    turn,
)  # fmt: skip
from .test_backup_in_turn import boss as boss
from .test_backup_in_turn import server as server
from .test_backup_in_turn import world as world

__all__ = ["pytestmark"]


def running(server: Any, boss: Any) -> Operation:
    operation = take(boss, server.a)
    start(operation, begin(operation)[0])
    return operation


def done(operation: Operation) -> None:
    close(operation, end(operation, finished()))


def later(operation: Operation, minutes: int) -> None:
    Operation.objects.filter(pk=operation.pk).update(
        turn_asked_at=timezone.now() - timedelta(minutes=minutes)
    )


def test_one_who_asks_again_and_again_does_not_pass_who_waits(server, boss):
    first, waiting = running(server, boss), take(boss, server.b, "k2")
    assert ask(waiting) == WAIT
    done(first)
    newcomer = take(boss, server.a, "k3")
    assert ask(newcomer) == WAIT and held(newcomer) == set()
    assert ask(waiting) != WAIT and turn(server) in held(waiting)
    assert ask(newcomer) == WAIT


def test_the_order_is_that_of_the_approvals(server, boss):
    holder = make_operation()  # holds no service that one of the two would need
    leases.acquire(holder, [turn(server)], timedelta(hours=1))
    asked_earlier, approved_earlier = take(boss, server.b, "k2"), take(boss, server.a, "k3")
    for operation, hours in ((asked_earlier, 1), (approved_earlier, 2)):
        revision = services.latest_revision(operation)
        Approval.objects.create(
            operation=operation, plan_revision=revision, plan_digest=revision.digest,
            approver=boss, approved_at=timezone.now() - timedelta(hours=hours),
        )  # fmt: skip
        assert ask(operation) == WAIT
    leases.release(holder)
    assert ask(asked_earlier) == WAIT
    assert ask(approved_earlier) != WAIT


def test_one_whose_service_somebody_holds_stops_nobody(server, boss):
    first, waiting = running(server, boss), take(boss, server.b, "k2")
    assert ask(waiting) == WAIT
    done(first)
    restart = make_operation()
    leases.acquire(restart, [f"service:{server.on.pk}.two.service"], timedelta(minutes=5))
    newcomer = take(boss, server.a, "k3")
    assert ask(newcomer) != WAIT


def test_one_that_has_ended_stops_nobody(server, boss):
    first, waiting = running(server, boss), take(boss, server.b, "k2")
    assert ask(waiting) == WAIT
    done(first)
    decisions.cancel(boss, waiting, "not tonight")
    assert ask(take(boss, server.a, "k3")) != WAIT


def test_one_that_nobody_asks_for_any_more_stops_nobody(server, boss):
    first, waiting = running(server, boss), take(boss, server.b, "k2")
    assert ask(waiting) == WAIT
    done(first)
    newcomer = take(boss, server.a, "k3")
    later(waiting, 29)
    assert ask(newcomer) == WAIT
    later(waiting, 31)
    assert ask(newcomer) != WAIT


def test_the_page_of_one_behind_another_says_that_it_waits(server, boss):
    first, waiting = running(server, boss), take(boss, server.b, "k2")
    assert ask(waiting) == WAIT
    done(first)
    newcomer = take(boss, server.a, "k3")
    assert ask(newcomer) == WAIT
    assert shown(boss, newcomer)["steps"][0]["note"] == (
        f"Waiting for another job on {server.on.name}."
    )
    found = shown(boss, newcomer)  # the word and the clock say what the step says
    assert (found["run_seconds"], found["waits_for_turn"]) == (None, True)
