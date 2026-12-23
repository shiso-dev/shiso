"""After M06-5: a wrong heartbeat channel is refused when it is saved, a job that is switched off
does not stop the heartbeat, a rule says on which side of its threshold it opens and in which unit,
and the times of a maintenance window are asked for as dates with a time."""

import dataclasses
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from base import scheduling
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring import heartbeat, schedule_runs
from monitoring.models import AlertRule
from monitoring.tests.channel_helpers import make_channel, webhook_channel

pytestmark = pytest.mark.django_db
SETTING = "monitoring.heartbeat_channel"


def check(value: str) -> None:
    configuration.check(Setting.objects.get(key=SETTING), value)


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("follow-up-admin"))
    return client


def test_the_heartbeat_channel_must_be_an_active_webhook_channel():
    webhook_channel("https://93.184.216.34", name="Watchdog")
    webhook_channel("https://93.184.216.34", name="Old", active=False)
    make_channel("email", "Mail")
    check("Watchdog")
    check("")  # off
    for wrong in ("Watchdg", "Old", "Mail"):
        with pytest.raises(ValueError, match="active webhook channel"):
            check(wrong)


def test_a_job_that_is_switched_off_does_not_stop_the_heartbeat(monkeypatch, settings):
    job = dataclasses.replace(scheduling.declared()[0], enabled_by="SHISO_TEST_JOB")
    monkeypatch.setattr(scheduling, "declared", lambda: [job])
    monkeypatch.setattr(
        schedule_runs, "last_success", lambda job_id: timezone.now() - timedelta(days=400)
    )
    settings.SHISO_TEST_JOB = True
    assert not heartbeat.is_healthy()
    settings.SHISO_TEST_JOB = False
    assert heartbeat.is_healthy()


@pytest.mark.parametrize(
    ("event_type", "side", "unit", "opens_when"),
    [
        ("disk_usage_high", "above", "%", "above 85 %"),
        ("disk_full_forecast", "below", "days", "below 7 days"),
        ("endpoint_failing", "above", "", "above 399"),
    ],
)
def test_a_rule_says_when_it_opens(api, event_type, side, unit, opens_when):
    rule = AlertRule.objects.get(event_type=event_type)
    data = api.get(f"/api/v1/models/monitoring.alertrule/{rule.pk}").json()
    assert (data["comparator_label"], data["unit"]) == (side, unit)
    assert data["opens_when"] == opens_when


def test_the_times_of_a_window_are_asked_for_as_a_date_with_a_time(api):
    form = api.get("/api/v1/views/monitoring.MaintenanceWindow").json()["form"]

    def inputs(node: Any) -> Any:
        if node.get("input"):
            yield node["field"], node["input"]["type"]
        for child in node.get("children", []):
            yield from inputs(child)

    found = dict(inputs(form))
    assert found["starts_at"] == found["ends_at"] == "datetime"
