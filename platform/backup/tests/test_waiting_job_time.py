"""A job that waits for its turn does not count as running."""

from datetime import timedelta
from typing import Any

from django.utils import timezone

from fleet.operations import decisions
from fleet.operations.models import Operation
from workflows import activities

from .backup_helpers import begin, end, finished, start, take
from .test_backup_in_turn import (
    WAIT,
    ask,
    boss,
    close,
    one_connection,
    server,
    shown,
    world,
)  # fmt: skip

__all__ = ["boss", "one_connection", "server", "world"]
pytestmark = __import__("pytest").mark.django_db


def times(operation: Operation) -> tuple[Any, Any]:
    operation.refresh_from_db()
    return operation.started_at, operation.finished_at


def test_the_clock_starts_when_the_job_gets_its_turn(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    step = begin(first)[0]
    assert times(first)[0] is not None
    assert ask(second) == WAIT
    assert times(second) == (None, None)
    assert shown(boss, second)["run_seconds"] is None
    start(first, step)
    close(first, end(first, finished()))
    before = timezone.now()
    ask(second)
    began = times(second)[0]
    assert began is not None and began >= before
    # asked again by a later attempt: the clock keeps its start
    Operation.objects.filter(pk=second.pk).update(started_at=began - timedelta(minutes=5))
    activities.run_action(str(second.pk))
    assert times(second)[0] == began - timedelta(minutes=5)


def test_a_job_cancelled_while_it_waits_never_ran(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    begin(first)
    assert ask(second) == WAIT
    second.refresh_from_db()
    decisions.cancel(boss, second, "not now")
    activities.run_action(str(second.pk))
    assert times(second)[0] is None
    assert shown(boss, second)["run_seconds"] is None
