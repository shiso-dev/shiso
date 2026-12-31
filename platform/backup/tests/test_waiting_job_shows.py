"""A job that waits for its turn says so to its page; a backup, which needs no approval, has no
approval among its steps, also when it is cancelled while it waits."""

from fleet.operations import decisions
from workflows import activities

from .backup_helpers import begin, take
from .test_backup_in_turn import (
    WAIT,
    ask,
    boss,
    one_connection,
    server,
    shown,
    world,
)  # fmt: skip

__all__ = ["boss", "one_connection", "server", "world"]
pytestmark = __import__("pytest").mark.django_db


def test_only_the_job_that_waits_for_its_turn_says_so(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    begin(first)
    assert ask(second) == WAIT
    assert shown(boss, first)["waits_for_turn"] is False
    assert shown(boss, second)["waits_for_turn"] is True


def test_a_backup_has_no_approval_step_also_when_cancelled_while_it_waits(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    begin(first)
    assert shown(boss, first)["skips_approval"] is True
    assert ask(second) == WAIT
    second.refresh_from_db()
    decisions.cancel(boss, second, "not now")
    activities.run_action(str(second.pk))
    found = shown(boss, second)
    assert (found["skips_approval"], found["passed_approval"]) == (True, True)
