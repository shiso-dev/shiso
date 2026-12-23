# ruff: noqa: E501
"""The alert rules know how often servers measure (`fleet.sample_interval_seconds`): "three in a
row" counts measurements, not minutes, and a measurement is missing only once the interval has
passed without one. An agent of an older version is played: it waits the interval after each round
(`test_alert_beat.py` has the fixed beat of the current one). A sample travels with its next
heartbeat (up to 36 seconds later), and SHISO keeps the minute it arrived in. The evaluator runs
once a minute, as its job does."""

import random
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.configuration import services as settings_services
from base.configuration import values
from base.configuration.models import Setting
from base.tests.authority_helpers import world as world  # noqa: F401
from discovery.observation import sample_stale_after
from fleet.agents import services
from fleet.tests.agents_helpers import make_agent
from monitoring import readings

from .alerts_helpers import (
    HEALTHY,
    T0,
    evaluate_at,
    incidents,
    kinds,
    minute,
    pager,
    prepare,
    put_env,
    put_host,
    record_sends,
    the_incident,
)
from .monitoring_helpers import probe_slot

pytestmark = pytest.mark.django_db

KEY = "fleet.sample_interval_seconds"
INTERVALS = [60, 75, 89, 90, 120, 180, 300, 600]
TOTAL = 1_000_000_000_000
OK = {"uptime_s": 1000, "disk_total_bytes": TOTAL, "disk_used_bytes": TOTAL * 0.5}
FULL = {**OK, "disk_used_bytes": TOTAL * 0.9}


def set_interval(seconds: int) -> None:
    Setting.objects.filter(key=KEY).update(value=str(seconds))
    values.forget()


def change_interval(seconds: int, at: int) -> None:
    """A person changes it on the screen at minute `at`."""
    person = User.objects.get(username="pager")
    settings_services.change(person, Setting.objects.get(key=KEY), str(seconds))
    values.forget()
    AuditEvent.objects.filter(action="setting.changed").update(occurred_at=minute(at))


def arrivals(every: int, start: float, end: float, seed: int = 1) -> Iterator[int]:
    """The minutes in which the samples of an agent that runs from `start` to `end` arrive."""
    dice, taken, seen = random.Random(seed), start * 60, set()
    while taken < end * 60:
        arrived = int((taken + dice.uniform(0, 36)) // 60)
        if arrived not in seen:  # SHISO keeps the first sample of a minute
            seen.add(arrived)
            yield arrived
        taken += every + dice.uniform(0, 5)  # the probes take up to 5 seconds, then it waits


def evaluate(start: int, end: int, event_type: str = "", until: str = "") -> int | None:
    """The evaluator in every minute; the minute in which the incident first is in `until`."""
    for i in range(start, end):
        evaluate_at(i)
        if until and incidents(event_type, state=until).exists():
            return i
    return None


@pytest.mark.parametrize("every", range(61, 121))
def test_a_measurement_that_came_is_hardly_ever_counted_as_missed(every):
    """Also just below a whole number of minutes, where a gap of two minutes is an ordinary one."""
    received = [minute(i) for i in arrivals(every, 0, 1000 * every / 60)]
    found = readings.measurements(
        received, received[0], received[-1], lambda *_: timedelta(seconds=every)
    )
    assert sum(not came for _, came in found) < len(received) / 50


def history(every: int) -> int:
    """Where a scenario starts to measure: enough healthy measurements before minute 0."""
    return -5 * every // 60


@pytest.fixture
def server(monkeypatch: Any) -> Any:
    pager()
    prepare()
    return make_agent()[0]


@pytest.mark.parametrize("every", INTERVALS)
@pytest.mark.parametrize("seed", [1, 2])
def test_a_healthy_server_and_a_healthy_odoo_are_never_reported(world, server, every, seed):
    set_interval(every)
    env = world.envs["A1-stg"]
    probe_slot(env, "e1", 0)
    end = max(30, 6 * every // 60)
    for i in arrivals(every, 0, end, seed):
        put_host(server, i, **OK)
        put_env(env, i, **HEALTHY)
    evaluate(0, end)
    assert list(incidents().values_list("subject", flat=True)) == []


@pytest.mark.parametrize("every", INTERVALS)
def test_a_server_that_goes_quiet_is_reported_after_three_missed_measurements_and_recovers(
    world, server, every
):
    set_interval(every)
    env = world.envs["A1-stg"]
    probe_slot(env, "e1", 0)
    for i in arrivals(every, history(every), 0):
        put_host(server, i, **OK)
        put_env(env, i, **HEALTHY)
    latest = 3 * every // 60 + 4
    opened = evaluate(0, latest, "agent_offline", "open")
    assert opened is not None and opened >= 2 * every // 60 - 1
    evaluate(opened + 1, latest)
    assert the_incident("service_down").state == "open"
    back = latest + 1
    last = back + 4 * every // 60 + 5
    for i in arrivals(every, back, last, 3):
        put_host(server, i, **OK)
        put_env(env, i, **HEALTHY)
    recovered = evaluate(back, last, "agent_offline", "recovered")
    assert recovered is not None and recovered >= back + 2 * every // 60 - 1
    evaluate(recovered + 1, last)
    assert the_incident("service_down").state == "recovered"


@pytest.mark.parametrize("every", INTERVALS)
def test_a_full_disk_opens_after_three_measurements_and_an_emptied_one_recovers(
    world, monkeypatch, server, every
):
    set_interval(every)
    calls = record_sends(monkeypatch)
    for i in arrivals(every, history(every), 0):
        put_host(server, i, **OK)
    full = sorted(arrivals(every, 0, 5 * every // 60 + 5, 2))
    for i in full:
        put_host(server, i, **FULL)
    end = full[-1] + 1
    opened = evaluate(0, end, "disk_usage_high", "open")
    if every >= 120:  # below that, a late sample can miss its minute
        assert opened == full[2]  # not before the third measurement, and at once after it
        assert the_incident("disk_usage_high").count == 3
    assert opened is not None and opened >= full[2]
    evaluate(opened + 1, end)
    empty = [i for i in arrivals(every, end, end + 5 * every // 60 + 5, 4) if i >= end]
    for i in empty:
        put_host(server, i, **OK)
    recovered = evaluate(end, empty[-1] + 1, "disk_usage_high", "recovered")
    assert recovered is not None and recovered >= empty[2]
    assert kinds(calls, "disk_usage_high") == ["opened", "recovered"]
    assert incidents("agent_offline").count() == 0


@pytest.mark.parametrize("every", [120, 300])
def test_a_measurement_counts_once_however_often_it_is_read(world, server, every):
    """Two full measurements in a row, then a good one: three passes read the second one again."""
    set_interval(every)
    step = every // 60
    for k, state in enumerate([OK, OK, OK, FULL, FULL, OK, FULL, FULL, OK, FULL, OK]):
        put_host(server, k * step, **state)
    evaluate(0, 11 * step)
    assert incidents().count() == 0
    for k in range(11, 16):
        put_host(server, k * step, **FULL)
    evaluate(11 * step, 16 * step)
    assert the_incident("disk_usage_high").count == 5


def test_a_longer_interval_set_while_a_server_is_offline_does_not_close_its_incident(world, server):
    """The last good measurements were a minute apart: they are not three new good ones."""
    for i in arrivals(60, -10, 0):
        put_host(server, i, **OK)
    evaluate(0, 6)
    assert the_incident("agent_offline").state == "open"
    change_interval(600, at=6)
    evaluate(6, 60)
    assert the_incident("agent_offline").state == "open"
    for i in arrivals(600, 60, 95):
        put_host(server, i, **OK)
    assert evaluate(60, 95, "agent_offline", "recovered") is not None


@pytest.mark.parametrize("changed", [0, 1, 5, 9, 11])
def test_a_shorter_interval_reports_no_server_that_still_waits_the_old_one(world, server, changed):
    """The agent hears of the change with its next heartbeat and first lets its wait end."""
    set_interval(600)
    before = sorted(arrivals(600, -50, 5))
    for i in before:
        put_host(server, i, **OK)
    change_interval(60, at=before[-1] + changed)
    first = before[-1] + 11
    for i in arrivals(60, first, first + 30):
        put_host(server, i, **OK)
    evaluate(before[-1], first + 30)
    assert incidents().count() == 0
    # from now on the new interval counts: silence is found within minutes
    assert evaluate(first + 30, first + 36, "agent_offline", "open") is not None


def test_an_open_incident_goes_on_through_a_shorter_interval(world, monkeypatch, server):
    set_interval(600)
    calls = record_sends(monkeypatch)
    before = sorted(arrivals(600, -30, 35))
    for i in before:
        put_host(server, i, **(FULL if i >= 0 else OK))
    evaluate(0, before[-1] + 1)
    assert the_incident("disk_usage_high").state == "open"
    change_interval(60, at=before[-1] + 1)
    first = before[-1] + 11
    for i in arrivals(60, first, first + 20):
        put_host(server, i, **(FULL if i < first + 10 else OK))
    evaluate(before[-1] + 1, first + 10)
    assert the_incident("disk_usage_high").state == "open"
    evaluate(first + 10, first + 20)
    assert the_incident("disk_usage_high").state == "recovered"
    assert kinds(calls, "disk_usage_high") == ["opened", "recovered"]
    assert incidents("agent_offline").count() == 0


def test_a_replaced_agent_takes_over_the_server(world, server):
    """Two agents on one server: the old one is revoked and its rows no longer count."""
    set_interval(300)
    for i in arrivals(300, -25, 0):
        put_host(server, i, **OK)
    evaluate(0, 20)
    assert the_incident("agent_offline").state == "open"
    type(server).objects.filter(pk=server.pk).update(revoked_at=minute(20))
    new = make_agent(host=server.host)[0]
    for i in arrivals(300, 21, 41):
        put_host(new, i, **OK)
    evaluate(20, 41)
    assert the_incident("agent_offline").state == "recovered"


def test_at_60_seconds_every_minute_is_one_measurement():
    """The rule of the default interval, minute by minute: nothing changes there."""
    dice = random.Random(7)
    minutes = [T0 + timedelta(minutes=i) for i in range(12)]
    for _ in range(300):
        received = [m for m in minutes if dice.random() < 0.6]
        found = readings.measurements(
            received, minutes[0], minutes[-1], lambda at: timedelta(seconds=60)
        )
        assert found == [(m, m in received) for m in minutes]


@pytest.mark.parametrize("every", range(120, 601, 20))
def test_a_healthy_agent_misses_no_measurement(every):
    for seed in range(20):
        received = [minute(i) for i in arrivals(every, 0, 200, seed)]
        found = readings.measurements(
            received, received[0], received[-1], lambda at: timedelta(seconds=every)
        )
        assert [at for at, arrived in found if not arrived] == []


@pytest.mark.parametrize("every", range(60, 121, 5))
def test_a_healthy_agent_never_misses_two_in_a_row(every):
    """Below two minutes the cut to whole minutes can hide one measurement, never two."""
    for seed in range(20):
        received = [minute(i) for i in arrivals(every, 0, 200, seed)]
        arrived = [
            a
            for _, a in readings.measurements(
                received, received[0], received[-1], lambda at: timedelta(seconds=every)
            )
        ]
        assert (False, False) not in list(zip(arrived, arrived[1:], strict=False))


def test_the_interval_has_one_reader():
    set_interval(240)
    assert services.sample_interval() == timedelta(seconds=240)
    assert make_agent()[0].sample_interval() == 240
    assert sample_stale_after() == timedelta(seconds=720)


def test_around_a_change_the_longer_interval_counts():
    pager()
    set_interval(600)
    change_interval(60, at=0)
    every = services.sample_intervals(minute(-60))

    def seconds(at: datetime) -> float:
        return every(at).total_seconds()

    # an agent that heard of it late still ends its old wait
    assert [seconds(minute(i)) for i in (-30, -1, 0, 11, 12, 30)] == [600, 600, 600, 600, 60, 60]
    assert every(minute(-5), minute(30)) == timedelta(seconds=600)


@pytest.mark.parametrize("stored", ["often", "0", "-5", "9" * 400])
def test_a_bad_stored_interval_corrected_on_the_screen_does_not_stop_the_alerts(server, stored):
    """Until then the default counted, whatever the text; the event of the change keeps the text."""
    Setting.objects.filter(key=KEY).update(value=stored)  # a hand edit, past the form
    change_interval(120, at=0)
    every = services.sample_intervals(minute(-60))
    assert every(minute(-30)) == timedelta(seconds=60)
    for i in arrivals(60, -10, 0):
        put_host(server, i, **OK)
    assert evaluate(0, 12, "agent_offline", "open") is not None
