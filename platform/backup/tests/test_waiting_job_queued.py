"""A job that waits for its turn is "Queued" wherever its status is read: list, group, filter and
page. It is "Running" from its turn on."""

import json

import pytest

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


def with_status(user, word: str) -> set[str]:
    domain = json.dumps([["status", "in", [word]]])
    rows = api_as(user).get(OPERATIONS, {"domain": domain}).json()["results"]
    return {row["id"] for row in rows}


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
    assert with_status(boss, "Queued") == {str(second.pk)}
    assert with_status(boss, "Running") == {str(first.pk)}
    assert groups(boss) == {"Queued": 1, "Running": 1}

    assert ask(second) == WAIT  # asked again: still so
    assert word(boss, second) == ("Queued", "Queued")

    start(first, step)
    close(first, end(first, finished()))
    assert ask(second) != WAIT
    assert word(boss, second) == ("Running", "Running")
    assert with_status(boss, "Running") == {str(second.pk)}
    assert with_status(boss, "Queued") == set()


def test_a_cancelled_wait_says_cancelling(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    begin(first)
    assert ask(second) == WAIT
    second.refresh_from_db()
    decisions.cancel(boss, second, "not now")
    assert word(boss, second) == ("Cancelling", "Cancelling")
