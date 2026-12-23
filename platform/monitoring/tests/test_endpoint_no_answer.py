"""A website that does not answer (the probe stores status 0 on a time-out or a TLS error) is a
failed endpoint for the alert as it is for health, and a stopped service pages once."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest

from base.accounts.models import User
from base.tests.authority_helpers import world as world  # noqa: F401

from .alerts_helpers import (
    HEALTHY,
    incidents,
    kinds,
    minute,
    mod,
    model,
    monitored,
    pager,
    record_sends,
    rule,
    the_incident,
    tick,
)

pytestmark = pytest.mark.django_db
ENDPOINT = "endpoint_failing"
HUNG = {"state": 1, "http_status": 0}
NO_ANSWER = {"http_status": 0}  # an http probe reports no process state


@pytest.fixture
def calls(world: Any, monkeypatch: Any) -> list[tuple[str, str, str]]:
    pager()
    return record_sends(monkeypatch)


def run(env: Any, values: Mapping[str, float], first: int = 0, count: int = 3) -> None:
    for i in range(first, first + count):
        tick(env, i, values)


@pytest.mark.parametrize("values", [HUNG, NO_ANSWER, {"state": 1, "http_status": 101}])
def test_no_usable_answer_opens_one_endpoint_incident_and_recovers(
    world: Any, calls: Any, values: Any
) -> None:
    env = monitored(world)
    run(env, values, count=2)
    assert incidents().count() == 0
    run(env, values, first=2, count=4)
    assert the_incident(ENDPOINT).environment_id == env.pk
    assert incidents().count() == 1 and kinds(calls, ENDPOINT) == ["opened"]
    run(env, HEALTHY, first=6)
    assert the_incident(ENDPOINT).state == "recovered"
    assert kinds(calls, ENDPOINT) == ["opened", "recovered"]


def test_an_acknowledged_one_stays_silent(world: Any, calls: Any) -> None:
    env = monitored(world)
    run(env, HUNG)
    found = the_incident(ENDPOINT)
    mod("incidents").acknowledge(User.objects.get(username="pager"), found, "seen")
    run(env, HUNG, first=3)
    mod("evaluator").evaluate(minute(5) + timedelta(hours=9))  # past the reminder interval
    assert kinds(calls, ENDPOINT) == ["opened"]


@pytest.mark.parametrize(
    "values",
    [{"state": 1}, {"state": 1, "http_status": 200}, {"state": 1, "http_status": 302}],
    ids=["missing", "200", "302"],
)
def test_a_missing_value_or_a_good_status_opens_nothing(
    world: Any, calls: Any, values: Any
) -> None:
    env = monitored(world)
    run(env, values)
    assert incidents().count() == 0 and calls == []


def test_one_lost_sample_opens_nothing(world: Any, calls: Any) -> None:
    env = monitored(world)
    for i, values in enumerate([HEALTHY, HUNG, HEALTHY, HUNG, HUNG, HEALTHY]):
        tick(env, i, values)
    assert incidents().count() == 0


@pytest.mark.parametrize("status", [0, 502])
def test_a_stopped_service_pages_once(world: Any, calls: Any, status: Any) -> None:
    env = monitored(world)
    run(env, {"state": 0, "http_status": status}, count=5)
    assert the_incident("service_down").environment_id == env.pk
    assert incidents().count() == 1
    assert [(event, kind) for _, event, kind in calls] == [("service_down", "opened")]


def test_a_hung_service_that_then_stops_is_not_announced_as_recovered(
    world: Any, calls: Any
) -> None:
    env = monitored(world)
    run(env, HUNG)
    run(env, {"state": 0, "http_status": 0}, first=3, count=5)
    assert the_incident(ENDPOINT).state == "open"
    assert kinds(calls, ENDPOINT) == ["opened"] and kinds(calls) == ["opened"]


def test_a_maintenance_window_holds_it(world: Any, calls: Any) -> None:
    env = monitored(world)
    model("MaintenanceWindow").objects.create(
        environment=env, starts_at=minute(-1), ends_at=minute(60), reason="upgrade",
        created_by=User.objects.get(username="pager"),
    )  # fmt: skip
    run(env, HUNG)
    assert the_incident(ENDPOINT).during_maintenance
    assert calls == []


def test_an_administrators_threshold_still_applies_and_no_answer_still_fails(
    world: Any, calls: Any
) -> None:
    found = rule(ENDPOINT)
    found.threshold = 499
    found.save(update_fields=["threshold"])
    env = monitored(world)
    run(env, {"state": 1, "http_status": 404})
    assert incidents().count() == 0
    run(env, HUNG, first=3)
    assert the_incident(ENDPOINT).count == 3
