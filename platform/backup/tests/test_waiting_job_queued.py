"""A job that waits for its turn is "Queued" wherever its status is read: list, group, filter and
page. It is "Running" from its turn on."""

import json

import pytest

from base.accounts import action_reasons as reasons
from base.tests.authority_helpers import api_as
from fleet.operations import decisions
from fleet.operations.models import Operation

from .backup_helpers import begin, finished, start, take
from .test_backup_in_turn import (
    OPERATIONS,
    WAIT,
    ask,
    boss,
    close,
    end,
    one_connection,
    server,
    shown,
    world,
)  # fmt: skip

__all__ = ["boss", "one_connection", "server", "world"]
pytestmark = pytest.mark.django_db


def with_status(user, word: str, *of: Operation) -> set[str]:
    """Those of `of` among the rows the condition finds; the fixtures leave others behind."""
    domain = json.dumps([["status", "in", [word]]])
    rows = api_as(user).get(OPERATIONS, {"domain": domain}).json()["results"]
    assert {row["status"] for row in rows} <= {word}
    return {row["id"] for row in rows} & {str(one.pk) for one in of}


def chosen(user, key: str, *of: Operation) -> set[str]:
    """Those of `of` that the list's own filter finds."""
    rows = api_as(user).get(OPERATIONS, {"filter": key}).json()["results"]
    return {row["id"] for row in rows} & {str(one.pk) for one in of}


def groups(user) -> dict[str, int]:
    found = api_as(user).get(f"{OPERATIONS}?group_by=status").json()["groups"]
    return {group["value"]: group["count"] for group in found}


def word(user, operation: Operation) -> tuple[str, str]:
    found = shown(user, operation)
    return found["status"], found["status_look"]["label"]


def test_one_that_waits_is_queued_until_it_has_its_turn(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    step = begin(first)[0]
    assert ask(second) == WAIT
    assert word(boss, second) == ("Queued", "Queued")
    assert shown(boss, second)["status_look"]["icon"] == "clock"
    assert word(boss, first) == ("Running", "Running")
    assert with_status(boss, "Queued", first, second) == {str(second.pk)}
    assert with_status(boss, "Running", first, second) == {str(first.pk)}
    assert chosen(boss, "queued", first, second) == {str(second.pk)}
    assert chosen(boss, "running", first, second) == {str(first.pk)}
    waiting = groups(boss)
    assert waiting["Running"] == 1

    assert ask(second) == WAIT  # asked again: still so
    assert word(boss, second) == ("Queued", "Queued")

    start(first, step)
    close(first, end(first, finished()))
    assert ask(second) != WAIT
    assert word(boss, second) == ("Running", "Running")
    assert with_status(boss, "Running", first, second) == {str(second.pk)}
    assert with_status(boss, "Queued", first, second) == set()
    assert chosen(boss, "running", first, second) == {str(second.pk)}
    assert chosen(boss, "queued", first, second) == set()
    after = groups(boss)
    assert (after.get("Queued", 0), after["Running"]) == (waiting["Queued"] - 1, 1)


def test_a_late_decision_on_one_that_waits_says_queued(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    begin(first)
    assert ask(second) == WAIT
    offered = shown(boss, second)["actions"]
    assert offered["reject"]["reason"] == reasons.DECIDED_TOO_LATE["queued"]


def test_a_cancelled_wait_says_cancelling(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    begin(first)
    assert ask(second) == WAIT
    second.refresh_from_db()
    decisions.cancel(boss, second, "not now")
    assert word(boss, second) == ("Cancelling", "Cancelling")
