# ruff: noqa: E501
"""M06-3 (a), (b), (j) and the event types: the evaluator turns failed samples in a row into one
incident. `evaluator.evaluate(now)` judges the complete minutes before `now`'s minute (see
alerts_helpers). Nothing here needs M06-5: sends are recorded by replacing `dispatch.send`."""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.configuration import values
from base.configuration.models import Setting
from base.tests.authority_helpers import world as world  # noqa: F401
from fleet.tests.agents_helpers import make_agent

from .alerts_helpers import (
    DOWN,
    HEALTHY,
    evaluate_at,
    incidents,
    kinds,
    minute,
    mod,
    model,
    monitored,
    pager,
    prepare,
    put_env,
    put_host,
    put_platform,
    record_sends,
    the_incident,
    tick,
    xmin,
)

pytestmark = pytest.mark.django_db


def test_two_failed_samples_open_nothing_the_third_opens_one_incident_and_a_fourth_joins_it(
    world, monkeypatch
):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    tick(env, 0, DOWN)
    tick(env, 1, DOWN)
    assert incidents("service_down").count() == 0 and calls == []
    tick(env, 2, DOWN)
    first = the_incident()
    assert (first.state, first.count, first.environment_id) == ("open", 3, env.pk)
    assert kinds(calls) == ["opened"]
    tick(env, 3, DOWN)
    again = the_incident()  # still one row, the same one
    assert (again.pk, again.count) == (first.pk, 4)
    assert again.last_seen_at > first.last_seen_at
    assert kinds(calls) == ["opened"]  # a repeat is not another message


def test_a_missing_sample_counts_as_failed_so_a_silent_agent_cannot_hide_an_outage(
    world, monkeypatch
):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    tick(env, 0, None)
    tick(env, 1, None)
    assert incidents("service_down").count() == 0
    tick(env, 2, None)
    assert the_incident().count == 3 and kinds(calls) == ["opened"]


def test_a_missing_sample_is_not_a_good_one(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    for i in range(3):
        tick(env, i, DOWN)
    tick(env, 3, HEALTHY)
    tick(env, 4, None)  # silence between two good samples does not count as good
    tick(env, 5, HEALTHY)
    tick(env, 6, HEALTHY)
    assert the_incident().state == "open"  # three good in a row is only reached at minute 7
    tick(env, 7, HEALTHY)
    assert the_incident().state == "recovered"


@pytest.mark.parametrize("skew", [timedelta(hours=2), -timedelta(hours=3)])
def test_healthy_samples_with_a_skewed_agent_clock_are_present_not_missing_and_open_nothing(
    world, monkeypatch, skew
):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    for i in range(5):
        put_env(env, i, agent_at=minute(i) + skew, **HEALTHY)
        evaluate_at(i)
    assert incidents().count() == 0 and calls == []


@pytest.mark.parametrize("skew", [timedelta(hours=2), -timedelta(hours=3)])
def test_a_stopped_service_is_found_whatever_the_agent_clock_says(world, monkeypatch, skew):
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    for i in range(3):
        put_env(env, i, agent_at=minute(i) + skew, **DOWN)
        evaluate_at(i)
    assert the_incident().count == 3


def test_an_unchanged_incident_is_not_written_again_and_a_healthy_fleet_writes_nothing(
    world, monkeypatch
):
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    for i in range(3):
        tick(env, i, HEALTHY)
    assert incidents().count() == 0
    for i in range(3, 6):
        tick(env, i, DOWN)
    before = xmin()
    assert before
    evaluate_at(5)  # the same minute again: nothing changed
    evaluate_at(5)
    assert xmin() == before


def test_an_environment_with_no_probe_and_a_host_that_never_sampled_open_nothing(
    world, monkeypatch
):
    pager()
    calls = record_sends(monkeypatch)
    prepare()
    make_agent(last_seen=timezone.now())  # an enrolled agent, no sample yet
    for i in range(6):
        evaluate_at(i)
    assert incidents().count() == 0 and calls == []


@pytest.mark.parametrize(
    ("event_type", "values"),
    [
        ("endpoint_failing", {"state": 1, "http_status": 503}),
        ("business_check_failing", {"state": 1, "http_status": 200, "check_ok": 0}),
    ],
)
def test_each_environment_layer_has_its_own_rule(world, monkeypatch, event_type, values):
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    for i in range(3):
        tick(env, i, values)
    found = the_incident(event_type)
    assert found.environment_id == env.pk
    assert incidents("service_down").count() == 0  # the process runs: only its own layer failed


def test_disk_over_the_threshold_opens_a_server_incident_for_that_server(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    prepare()
    agent, _ = make_agent()
    total = 1_000_000_000_000
    for i in range(-6, 0):
        put_host(agent, i, disk_total_bytes=total, disk_used_bytes=total * 0.5)
    for i in range(3):  # 90 percent, flat
        put_host(agent, i, disk_total_bytes=total, disk_used_bytes=total * 0.9)
        evaluate_at(i)
    found = the_incident("disk_usage_high")
    assert (found.host_id, found.environment_id) == (agent.host_id, None)


def test_a_server_that_goes_quiet_opens_agent_offline_for_the_server(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    prepare()
    agent, _ = make_agent()
    for i in range(-6, 0):
        put_host(agent, i, uptime_s=1000)
    for i in range(3):
        evaluate_at(i)  # no sample
    assert the_incident("agent_offline").host_id == agent.host_id


def test_the_database_size_rule_reads_the_newest_hourly_platform_sample_against_the_setting(
    world, monkeypatch
):
    pager()
    record_sends(monkeypatch)
    prepare()
    Setting.objects.filter(key="monitoring.database_size_limit_mb").update(value="1")
    values.forget()
    put_platform(-1, 500_000)  # the sample is hourly: minutes with no row are not failures here
    for i in range(5):
        evaluate_at(i)
    assert incidents("database_size_high").count() == 0
    put_platform(5, 5_000_000)
    for i in range(5, 8):
        evaluate_at(i)
    found = the_incident("database_size_high")
    assert (found.environment_id, found.host_id) == (None, None)


def test_an_add_on_rule_is_one_record_over_its_own_metric_and_the_evaluator_reads_it(
    world, monkeypatch
):
    """No hook beyond data (decision 0162, point 6): a rule over `probe.http_ms` that nothing in
    the evaluator names."""
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    model("AlertRule").objects.create(
        event_type="slow_answer", label="Slow answer", metric="probe.http_ms", comparator="gt",
        default_threshold=1000, threshold=1000, default_severity="warning", severity="warning",
        failed_samples=3, good_samples=3, holdable=True,
    )  # fmt: skip
    for i in range(2):
        tick(env, i, {**HEALTHY, "http_ms": 5000})
    assert incidents("slow_answer").count() == 0
    tick(env, 2, {**HEALTHY, "http_ms": 5000})
    assert the_incident("slow_answer").environment_id == env.pk


def test_an_alert_that_fails_to_send_does_not_stop_the_evaluator(world, monkeypatch):
    pager()

    def broken(recipient, incident, kind):
        raise RuntimeError("the mail server is down")

    monkeypatch.setattr(mod("dispatch"), "send", broken)
    env = monitored(world)
    for i in range(3):
        tick(env, i, DOWN)  # no exception reaches here
    assert the_incident().count == 3
    for i in range(3, 6):  # and it keeps judging afterwards
        tick(env, i, HEALTHY)
    assert the_incident().state == "recovered"


def test_one_recipient_failing_does_not_stop_the_others(world, monkeypatch):
    from base.tests.invitations_grants_helpers import make_admin

    from .alerts_helpers import make_incident

    first, second = make_admin("first"), make_admin("second")
    seen: list[str] = []

    def send(recipient, incident, kind):
        if recipient.pk == min(first.pk, second.pk):
            raise RuntimeError("no")
        seen.append(recipient.username)

    monkeypatch.setattr(mod("dispatch"), "send", send)
    mod("dispatch").dispatch(make_incident(environment=world.envs["A1-stg"]), "opened")
    assert len(seen) == 1


def test_no_event_type_is_named_in_the_engine_code():
    """Rules are data (Q13, decision 0162): the engine files do not list the core event types."""
    from pathlib import Path

    root = Path(mod("evaluator").__file__).parent
    keys = (
        "service_down",
        "endpoint_failing",
        "agent_offline",
        "disk_usage_high",
        "database_size_high",
        "operation_failed",
    )
    for name in ("evaluator.py", "incidents.py", "dispatch.py", "recipients.py", "maintenance.py"):
        text = (root / name).read_text("utf-8")
        assert not [k for k in keys if k in text], (name, [k for k in keys if k in text])
