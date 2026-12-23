"""Alerts of servers that measure seldom or were cut off, minute by minute: a shorter interval does
not make a waiting server look offline, and the end of a maintenance window sends no message about
a service that is back."""

import random
from datetime import timedelta
from typing import Any

import pytest

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.configuration import services as settings_services
from base.configuration import values
from base.configuration.models import Setting
from base.tests.authority_helpers import world as world  # noqa: F401
from fleet.agents import services
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_operation
from monitoring import readings

from .alerts_helpers import (
    DOWN,
    HEALTHY,
    evaluate_at,
    incidents,
    kinds,
    minute,
    model,
    monitored,
    pager,
    put_env,
    put_host,
    record_sends,
    the_incident,
)
from .test_alerts_follow_the_sample_interval import KEY, OK, evaluate, set_interval
from .test_alerts_follow_the_sample_interval import server as server

pytestmark = pytest.mark.django_db
END = 120  # the minute in which the maintenance window ends


def change_interval(seconds: int, at: int) -> None:
    """A person changes it on the screen at minute `at`; earlier changes keep their time."""
    person = User.objects.get(username="pager")
    settings_services.change(person, Setting.objects.get(key=KEY), str(seconds))
    values.forget()
    newest = AuditEvent.objects.filter(action="setting.changed").latest("pk")
    AuditEvent.objects.filter(pk=newest.pk).update(occurred_at=minute(at))


# ---- a fixed beat ----


@pytest.mark.parametrize("every", [60, 61, 75, 89, 90, 119, 120, 121, 150, 300, 600])
def test_a_healthy_agent_with_a_fixed_beat_never_misses_two_in_a_row(every):
    """Its place within the minute hardly moves, so each place must do (a server's clock can be
    wrong): also the one where samples arrive now before and now after the turn of the minute.
    From two minutes up none is missed."""
    dice = random.Random(every)
    for start in range(0, every, every // 60):
        taken = [start + every * k for k in range(200)]
        received = [
            minute(i) for i in sorted({int((t + dice.uniform(0, 36)) // 60) for t in taken})
        ]
        found = readings.measurements(
            received, received[0], received[-1], lambda *_: timedelta(seconds=every)
        )
        came = [arrived for _, arrived in found]
        assert (False, False) not in list(zip(came, came[1:], strict=False)), start
        assert every < 120 or all(came), start


@pytest.mark.parametrize("every", [60, 120, 180, 300, 600])
@pytest.mark.parametrize("clock", [-5, 0, 4])
def test_a_beat_of_whole_minutes_misses_none(every, clock):
    """The agent starts such a round 5 to 15 seconds after the turn of the minute, so that three
    in a row take three measurements and not more. A clock some seconds wrong does not matter."""
    dice = random.Random(every)
    for second in range(5, 16):
        taken = [second + clock + every * k for k in range(500)]
        # the probes take up to 5 seconds, the next heartbeat comes within 36
        received = [
            minute(int((t + dice.uniform(0, 5) + dice.uniform(0, 36)) // 60)) for t in taken
        ]
        found = readings.measurements(
            received, received[0], received[-1], lambda *_: timedelta(seconds=every)
        )
        assert found == [(at, True) for at in received]


# ---- a shorter interval ----


@pytest.mark.parametrize("cut", [3, 5, 7])
def test_a_shorter_interval_set_while_a_server_is_cut_off_reports_nothing(world, server, cut):
    """The measurement of minute 10 arrives `cut` minutes late, and only then does the agent hear
    of the change of minute 11. It still ends its old wait: the next measurement is at 20."""
    set_interval(600)
    for i in range(-50, 10, 10):
        put_host(server, i, **OK)
    put_host(server, 10 + cut, **OK)
    for i in range(20, 40):
        put_host(server, i, **OK)
    evaluate(0, 11)
    change_interval(60, at=11)
    evaluate(11, 40)
    assert incidents().count() == 0
    # from now on the new interval counts: silence is found within minutes
    assert evaluate(40, 44, "agent_offline", "open") is not None


def test_each_interval_counts_for_one_more_of_its_own_after_it_was_shortened():
    """600 to 300 at minute 0 and to 60 at minute 1: an agent may still wait the first one out."""
    pager()
    set_interval(600)
    change_interval(300, at=0)
    change_interval(60, at=1)
    every = services.sample_intervals(minute(-60))
    found = [every(minute(i)).total_seconds() for i in (-1, 0, 5, 10, 11, 12, 30)]
    assert found == [600, 600, 600, 600, 600, 60, 60]


def test_a_longer_interval_counts_at_once_also_right_after_a_shorter_one():
    pager()
    set_interval(120)
    change_interval(60, at=0)
    change_interval(600, at=1)
    every = services.sample_intervals(minute(-60))
    assert [every(minute(i)).total_seconds() for i in (-1, 1, 30)] == [120, 600, 600]


# ---- the end of a maintenance window ----


@pytest.fixture
def held(world: Any, monkeypatch: Any) -> Any:
    """An environment in a window that ends at `END`, and the messages that were sent."""
    admin = pager()
    calls = record_sends(monkeypatch)
    environment = monitored(world)
    model("MaintenanceWindow").objects.create(
        environment=environment, starts_at=minute(0), ends_at=minute(END), reason="Planned upgrade",
        created_by=admin,
    )  # fmt: skip
    return environment, calls


def measured(every: int, phase: int, last: int) -> range:
    """The minutes of the measurements, one interval apart; one is at `END + phase`."""
    step = every // 60
    return range((END + phase) % step, last + 1, step)


BEATS = [(60, 0), (300, 0), (300, 4), (600, 0), (600, 9)]


@pytest.mark.parametrize(("every", "phase"), BEATS)
@pytest.mark.parametrize("back", [20, 10, 1, 0])
def test_a_service_that_came_back_before_the_end_of_the_window_sends_nothing(
    held, every, phase, back
):
    environment, calls = held
    set_interval(every)
    last = END + 4 * every // 60 + 3
    for i in measured(every, phase, last):
        put_env(environment, i, **(DOWN if i < END - back else HEALTHY))
    evaluate(END - back - 2, last)
    assert the_incident().state == "recovered"
    assert calls == []


@pytest.mark.parametrize(("every", "phase"), BEATS)
def test_a_service_that_is_still_down_is_reported_once_with_its_next_measurement(
    held, every, phase
):
    environment, calls = held
    set_interval(every)
    last = END + phase + 3 * every // 60
    for i in measured(every, phase, last):
        put_env(environment, i, **DOWN)
    evaluate(END - 3, END + phase)
    assert calls == []
    evaluate(END + phase, last)
    assert kinds(calls) == ["opened"]


def test_an_agent_that_stays_silent_after_the_window_is_reported_once(held):
    """No measurement comes: the first one that is missed after the window counts."""
    environment, calls = held
    set_interval(300)
    for i in range(0, 100, 5):
        put_env(environment, i, **HEALTHY)
    evaluate(END - 3, END)
    assert the_incident().state == "open" and calls == []
    evaluate(END, END + 8)
    assert kinds(calls) == ["opened"]


def test_an_incident_whose_measurements_no_longer_say_anything_is_still_reported(held):
    """Neither failed nor good for longer than a recovery takes: a person must look."""
    environment, calls = held
    set_interval(300)
    for i in range(0, END + 40, 5):
        put_env(environment, i, **(DOWN if i < END else {"http_status": 200}))
    evaluate(END - 3, END + 10)
    assert calls == []
    evaluate(END + 10, END + 30)
    assert kinds(calls) == ["opened"]


def test_an_operation_that_failed_in_the_window_is_reported_when_it_ends(held):
    """It has no next measurement to wait for."""
    environment, calls = held
    set_interval(600)
    operation = make_operation()
    OperationTarget.objects.create(
        operation=operation, target_environment=environment, client=environment.project.client
    )
    Operation.objects.filter(pk=operation.pk).update(
        state=Operation.State.FAILED, updated_at=minute(90) + timedelta(seconds=20)
    )
    evaluate(90, END - 1)
    assert incidents("operation_failed").get().during_maintenance is True and calls == []
    evaluate_at(END - 1)  # the first pass after the end
    assert kinds(calls, "operation_failed") == ["opened"]
