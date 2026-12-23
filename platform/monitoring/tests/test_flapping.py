"""M06-3 (c), Q17 and the owner's "alert noise" risk: a flapping service is one incident and one
recovery message, not many."""

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401

from .alerts_helpers import (
    DOWN,
    HEALTHY,
    incidents,
    kinds,
    monitored,
    pager,
    record_sends,
    the_incident,
    tick,
)

pytestmark = pytest.mark.django_db


def test_fail_fail_fail_ok_fail_ok_ok_ok_gives_one_incident_and_one_recovery_message(
    world, monkeypatch
):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    for i, values in enumerate([DOWN, DOWN, DOWN, HEALTHY, DOWN, HEALTHY, HEALTHY, HEALTHY]):
        tick(env, i, values)
    found = the_incident()
    assert incidents("service_down").count() == 1
    assert found.state == "recovered" and found.recovered_at is not None
    assert found.count == 4  # the failure after the first good sample joined the same incident
    assert kinds(calls) == ["opened", "recovered"]


def test_a_failure_after_a_recovery_is_a_new_incident(world, monkeypatch):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    for i, values in enumerate([DOWN] * 3 + [HEALTHY] * 3 + [DOWN] * 3):
        tick(env, i, values)
    assert incidents("service_down").count() == 2
    assert sorted(incidents("service_down").values_list("state", flat=True)) == [
        "open",
        "recovered",
    ]
    assert kinds(calls) == ["opened", "recovered", "opened"]


def test_a_long_flap_never_makes_a_second_open_incident(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    pattern = [DOWN] * 3 + [HEALTHY, DOWN] * 10  # good never reaches three in a row
    for i, values in enumerate(pattern):
        tick(env, i, values)
    assert incidents("service_down", state__in=["open", "acknowledged"]).count() == 1
    assert incidents("service_down").count() == 1
