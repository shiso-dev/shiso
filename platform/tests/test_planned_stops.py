"""An Odoo that somebody stopped on purpose raises no alarm; one that is down for any other reason
does. Samples arrive in order and the evaluator judges them."""

# ruff: noqa: F811
from datetime import timedelta
from typing import Any

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.operations_helpers import env_target
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from workflows.tests.service_control_helpers import host, make_runtime, verb_op

from monitoring.tests.alerts_helpers import (
    HEALTHY,
    evaluate_at,
    incidents,
    minute,
    monitored,
    put_env,
    put_host,
    tick,
)

pytestmark = pytest.mark.django_db
S = Operation.State
ALARMS = ["service_down", "endpoint_failing", "business_check_failing"]
UP = {**HEALTHY, "check_ok": 1}
# a stopped process is the service rule's alert, so the endpoint fails on samples without the state
BAD = {"state": 0, "check_ok": 0}
NO_ANSWER = {"http_status": 503}
DOWN_ALARMS = ["business_check_failing", "service_down"]
SAMPLES = {"down": (BAD, DOWN_ALARMS), "no answer": (NO_ANSWER, ["endpoint_failing"])}


class Odoo:
    """An environment with a probe and one or more Odoo services."""

    def __init__(self, world: Any, *units: str, key: str = "A1-stg", server: Any = None) -> None:
        self.env = monitored(world, key)
        self.host = server or host()
        self.units = units or (f"odoo-{key.lower()}.service",)
        for unit in self.units:
            make_runtime(self.host, unit, [self.env])
        self.boss = make_admin(f"stopper-{key}")

    def did(self, verb: str, at: int, unit: str = "", end: str = S.SUCCEEDED) -> None:
        """A service operation that ended half a minute into minute `at`: from the environment, or
        from the page of one service."""
        target = {"type": "host", "id": self.host.pk} if unit else env_target(self.env)
        arguments = {"unit": unit} if unit else {}
        op = verb_op(self.boss, verb, [target], arguments, key=f"{verb}-{at}-{unit}")
        when = minute(at) + timedelta(seconds=30)
        Operation.objects.filter(pk=op.pk).update(
            state=end, created_at=when, started_at=when, finished_at=when
        )

    def samples(self, first: int, last: int, values: dict[str, int]) -> None:
        for i in range(first, last + 1):
            tick(self.env, i, values)

    def alarms(self) -> list[str]:
        found = incidents(environment=self.env, rule__event_type__in=ALARMS)
        return sorted(found.values_list("rule__event_type", flat=True))


@pytest.mark.parametrize("how", SAMPLES)
def test_without_a_stop_an_odoo_that_is_down_raises_its_alarms(world, how):
    odoo = Odoo(world)
    values, expected = SAMPLES[how]
    odoo.samples(0, 4, values)
    assert odoo.alarms() == expected


@pytest.mark.parametrize("how", SAMPLES)
def test_a_stop_on_purpose_raises_no_alarm_and_leaves_the_neighbour_alone(world, how):
    values, expected = SAMPLES[how]
    odoo = Odoo(world)
    neighbour = Odoo(world, key="A2-stg", server=odoo.host)
    odoo.did("stop", 0)
    for i in range(1, 6):
        put_env(neighbour.env, i, **values)
        odoo.samples(i, i, values)
    assert odoo.alarms() == []
    assert neighbour.alarms() == expected


def test_the_servers_own_alarms_are_not_held_back(world):
    odoo = Odoo(world)
    agent, _ = make_agent(host=odoo.host)
    total = 1_000_000_000_000
    for i in range(-6, 0):
        put_host(agent, i, disk_total_bytes=total, disk_used_bytes=total * 0.5)
    odoo.did("stop", 0)
    for i in range(1, 4):
        put_host(agent, i, disk_total_bytes=total, disk_used_bytes=total * 0.9)
        odoo.samples(i, i, BAD)
    assert incidents("disk_usage_high").get().host_id == odoo.host.pk
    assert odoo.alarms() == []


def test_a_stop_stays_quiet_when_the_agent_says_nothing(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    for i in range(1, 6):
        evaluate_at(i)
    assert odoo.alarms() == []


def test_the_last_good_sample_from_before_the_stop_may_arrive_after_it(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    put_env(odoo.env, 1, agent_at=minute(0), **UP)
    evaluate_at(1)
    odoo.samples(2, 6, BAD)
    assert odoo.alarms() == []


def test_seen_running_again_and_then_down_it_alarms_as_always(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.samples(1, 4, BAD)
    assert odoo.alarms() == []
    odoo.samples(5, 7, UP)  # somebody started it on the server
    odoo.samples(8, 11, BAD)
    assert odoo.alarms() == DOWN_ALARMS


def test_after_a_start_the_quiet_time_is_over(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.samples(1, 3, BAD)
    assert odoo.alarms() == []
    odoo.did("start", 4)
    odoo.samples(5, 8, BAD)  # it did not come up
    assert odoo.alarms() == DOWN_ALARMS


@pytest.mark.parametrize("end", [S.FAILED, S.NEEDS_ATTENTION, S.CANCELED, S.RUNNING])
def test_a_stop_that_did_not_succeed_is_no_planned_stop(world, end):
    odoo = Odoo(world)
    odoo.did("stop", 0, end=end)
    odoo.samples(1, 5, BAD)
    assert odoo.alarms() == DOWN_ALARMS


@pytest.mark.parametrize("verb", ["restart", "start"])
def test_only_a_stop_is_a_stop(world, verb):
    odoo = Odoo(world)
    odoo.did(verb, 0)
    odoo.samples(1, 5, BAD)
    assert odoo.alarms() == DOWN_ALARMS


def test_one_of_two_services_stopped_from_its_page_still_alarms(world):
    odoo = Odoo(world, "a.service", "b.service")
    odoo.did("stop", 0, "a.service")
    odoo.samples(1, 5, BAD)
    assert odoo.alarms() == DOWN_ALARMS


@pytest.mark.parametrize("how", ["one after the other", "together"])
def test_both_services_stopped_is_stopped_on_purpose(world, how):
    odoo = Odoo(world, "a.service", "b.service")
    if how == "together":
        odoo.did("stop", 0)
    else:
        odoo.did("stop", 0, "a.service")
        odoo.did("stop", 1, "b.service")
    odoo.samples(2, 6, BAD)
    assert odoo.alarms() == []


def test_an_alarm_that_is_open_at_the_stop_is_judged_on_and_recovers(world):
    odoo = Odoo(world)
    odoo.samples(0, 3, BAD)
    before = incidents("service_down", environment=odoo.env).get()
    odoo.did("stop", 3)
    odoo.samples(4, 6, BAD)
    after = incidents("service_down", environment=odoo.env).get()  # no second one
    assert (after.pk, after.state) == (before.pk, "open") and after.count > before.count
    odoo.samples(7, 9, UP)
    assert incidents("service_down", environment=odoo.env).get().state == "recovered"
