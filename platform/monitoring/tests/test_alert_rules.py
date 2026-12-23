# ruff: noqa: E501
"""M06-3 (1), (i), DAT-4 and DAT-15: alert rules are data with a default threshold and severity
that an administrator may change and an upgrade never overwrites; "last success older than X" and
the disk-full forecast are rules like the others. One global value per rule (owner question 1)."""

from datetime import timedelta
from typing import Any

import pytest

from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine import data_files
from fleet.tests.agents_helpers import make_agent
from monitoring.models.metric import SubjectKind

from .alerts_helpers import (
    array,
    evaluate_at,
    incidents,
    minute,
    mod,
    model,
    pager,
    prepare,
    put_host,
    put_row,
    record_sends,
    rule,
    the_incident,
)

from .monitoring_helpers import host_position  # isort: skip

pytestmark = pytest.mark.django_db
CORE = [
    "service_down", "endpoint_failing", "business_check_failing", "agent_offline",
    "disk_usage_high", "database_size_high", "operation_failed",
]  # fmt: skip
SEVERITIES = {"info", "warning", "critical"}


def test_the_core_event_types_are_declared_as_data_with_their_counts_and_holdable_flag():
    for key in CORE:
        found = rule(key)
        assert found.label and found.metric is not None
        assert found.severity == found.default_severity in SEVERITIES
        assert found.threshold == found.default_threshold
        assert (
            found.holdable is True
        )  # core health and metric alerts; backup and security are not core here
    for key in CORE[:6]:  # an operation failing is one event, not a run of samples
        assert (rule(key).failed_samples, rule(key).good_samples) == (3, 3)
    assert rule("disk_usage_high").default_threshold == 85


def test_an_administrators_change_survives_an_upgrade_and_the_defaults_are_rewritten():
    shipped = rule("disk_usage_high")
    original = (shipped.default_threshold, shipped.default_severity)
    shipped.threshold, shipped.severity = 70, "critical"  # the administrator
    shipped.default_threshold, shipped.default_severity = 1, "info"  # what an older version shipped
    shipped.save()
    data_files.load_data()  # the upgrade
    after = rule("disk_usage_high")
    assert (after.threshold, after.severity) == (70, "critical")
    assert (after.default_threshold, after.default_severity) == original
    assert model("AlertRule").objects.filter(event_type="disk_usage_high").count() == 1


def test_an_administrator_changes_a_rule_through_the_api_and_it_is_audited_and_others_cannot(world):
    url = f"/api/v1/models/monitoring.alertrule/{rule('disk_usage_high').pk}"
    assert (
        api_as(make_admin("boss"))
        .patch(url, {"threshold": 90, "severity": "critical"}, format="json")
        .status_code
        == 200
    )
    changed = rule("disk_usage_high")
    assert (changed.threshold, changed.severity, changed.default_threshold) == (90, "critical", 85)
    event = AuditEvent.objects.get(action="monitoring.alert_rule_changed")
    assert event.target_id == str(changed.pk)
    ops = make_user("ops")
    from base.accounts.models import Grant, Role

    Grant.objects.create(user=ops, role=Role.objects.get(key="operations"), client=world.a)
    assert api_as(ops).patch(url, {"threshold": 1}, format="json").status_code in (403, 404)
    assert rule("disk_usage_high").threshold == 90


def test_the_audit_event_types_of_this_packet_exist_and_carry_no_log_line_or_secret():
    from base.audit.models import AuditEventType

    wanted = {
        "monitoring.incident_acknowledged", "monitoring.alert_rule_changed",
        "monitoring.maintenance_window_created", "monitoring.maintenance_window_edited",
        "monitoring.maintenance_window_deleted", "monitoring.alert_mute_set",
    }  # fmt: skip
    found = {t.action: set(t.detail_keys) for t in AuditEventType.objects.filter(action__in=wanted)}
    assert set(found) == wanted
    forbidden = ("log", "line", "stdout", "stderr", "secret", "password", "token", "key_material")
    for action, keys in found.items():
        assert not [k for k in keys if any(word in k for word in forbidden)], (action, keys)


# ---- DAT-4: "last success older than 3 runs of the job's own interval" (Q-M06-3-a, B) ----


def declare(monkeypatch, **every: timedelta) -> list[str]:
    """Replace the registry's job list (`base.scheduling.declared`, the one list of jobs) by jobs
    with these intervals; the rule must read each job's own `every`, not one limit for all."""
    from base import scheduling

    jobs = [scheduling.ScheduledJob(id=name, every=at, workflow="X") for name, at in every.items()]
    monkeypatch.setattr(scheduling, "declared", lambda: jobs)
    return [job.id for job in jobs]


def test_the_schedule_rule_threshold_is_missed_runs_of_the_jobs_own_interval_default_three():
    found = rule("schedule_stale")
    assert found.threshold == found.default_threshold == 3  # missed runs, not seconds


def test_a_job_is_stale_after_three_of_its_own_intervals_a_minute_job_and_a_daily_job_differ(
    world, monkeypatch
):
    pager()
    calls = record_sends(monkeypatch)
    prepare()
    minute_every, day_every = timedelta(minutes=1), timedelta(days=1)
    declare(
        monkeypatch, minute_late=minute_every, minute_fresh=minute_every,
        daily_ok=day_every, daily_late=day_every,
    )  # fmt: skip
    ages = {
        "minute_late": timedelta(minutes=10),  # ten missed minutes: stale
        "minute_fresh": timedelta(seconds=30),
        "daily_ok": timedelta(days=2),  # two missed days: not yet stale
        "daily_late": timedelta(days=3, hours=1),  # three missed days: stale
    }
    monkeypatch.setattr(mod("schedule_runs"), "last_success", lambda job: minute(0) - ages[job])
    for i in range(3):
        evaluate_at(i)
    found = the_incident("schedule_stale")
    assert "minute_late" in found.subject and "daily_late" in found.subject
    assert "minute_fresh" not in found.subject and "daily_ok" not in found.subject
    assert (found.environment_id, found.host_id) == (None, None) and "opened" in [
        c[2] for c in calls
    ]


def test_the_rules_threshold_counts_missed_runs_so_raising_it_to_five_waits_longer(
    world, monkeypatch
):
    pager()
    record_sends(monkeypatch)
    prepare()
    stale = rule("schedule_stale")
    stale.threshold = 5
    stale.save()
    declare(monkeypatch, ten_minutes=timedelta(minutes=10))
    monkeypatch.setattr(
        mod("schedule_runs"), "last_success", lambda job: minute(0) - timedelta(minutes=40)
    )  # four missed runs at the start, a little over four at the last pass
    for i in range(4):
        evaluate_at(i)
    assert incidents("schedule_stale").count() == 0
    monkeypatch.setattr(
        mod("schedule_runs"), "last_success", lambda job: minute(4) - timedelta(minutes=70)
    )  # seven missed runs
    for i in range(4, 8):
        evaluate_at(i)
    assert "ten_minutes" in the_incident("schedule_stale").subject


def test_a_job_that_has_never_run_is_unknown_not_stale_and_recovery_follows_the_rule(
    world, monkeypatch
):
    pager()
    record_sends(monkeypatch)
    prepare()
    jobs = declare(monkeypatch, minute_job=timedelta(minutes=1), daily_job=timedelta(days=1))
    monkeypatch.setattr(mod("schedule_runs"), "last_success", lambda job: None)
    for i in range(4):
        evaluate_at(i)
    assert incidents("schedule_stale").count() == 0
    monkeypatch.setattr(
        mod("schedule_runs"), "last_success", lambda job: minute(0) - timedelta(days=4)
    )  # four missed days: stale for both jobs
    for i in range(4, 7):
        evaluate_at(i)
    assert the_incident("schedule_stale").state == "open"
    monkeypatch.setattr(mod("schedule_runs"), "last_success", lambda job: minute(7))
    for i in range(7, 7 + rule("schedule_stale").good_samples + 1):
        evaluate_at(i)
    assert the_incident("schedule_stale").state == "recovered" and jobs


# ---- DAT-15: the disk-full forecast ----

GB = 1_000_000_000


def disk_scenario(monkeypatch: Any, used_now: float, rate_per_day: float) -> Any:
    """A day of samples every 10 minutes ending at minute 0, then three evaluated minutes."""
    pager()
    record_sends(monkeypatch)
    prepare()
    agent, _ = make_agent()
    total = 1000 * GB
    for step in range(144, 0, -1):  # the 24 hours before minute 0
        age_days = step * 10 / (24 * 60)

        used = used_now - rate_per_day * age_days
        put_row(
            SubjectKind.HOST, agent.pk, minute(0) - timedelta(minutes=10 * step),
            array({host_position("disk_total_bytes"): total, host_position("disk_used_bytes"): used}),
        )  # fmt: skip
    for i in range(3):
        put_host(agent, i, disk_total_bytes=total, disk_used_bytes=used_now)
        evaluate_at(i)
    return agent


def test_a_disk_that_fills_within_seven_days_at_its_recent_rate_opens_a_forecast_incident(
    world, monkeypatch
):
    assert rule("disk_full_forecast").default_threshold == 7  # days
    agent = disk_scenario(monkeypatch, used_now=700 * GB, rate_per_day=200 * GB)  # full in 1.5 days
    found = the_incident("disk_full_forecast")
    assert (found.host_id, found.environment_id) == (agent.host_id, None)
    assert incidents("disk_usage_high").count() == 0  # 70 percent: not over the usage threshold


@pytest.mark.parametrize(
    ("used_now", "rate"),
    [(400 * GB, 10 * GB), (700 * GB, 0), (700 * GB, -50 * GB)],
    ids=["slow growth, 60 days left", "flat", "shrinking"],
)
def test_a_disk_that_will_not_fill_within_the_window_opens_no_forecast(
    world, monkeypatch, used_now, rate
):
    disk_scenario(monkeypatch, used_now=used_now, rate_per_day=rate)
    assert incidents("disk_full_forecast").count() == 0


def test_the_forecast_window_is_the_rules_threshold_in_days(world, monkeypatch):
    changed = rule("disk_full_forecast")
    changed.threshold = 1
    changed.save()
    disk_scenario(monkeypatch, used_now=700 * GB, rate_per_day=200 * GB)  # 1.5 days left > 1 day
    assert incidents("disk_full_forecast").count() == 0
