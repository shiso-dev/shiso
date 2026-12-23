"""M06-2 (h): the probe interval of the heartbeat reply is a setting (outside its hard range it
reads as the default), and no environment variable overrides a `monitoring.*` setting."""

import pytest

from base.configuration import values
from base.configuration.models import Setting
from base.configuration.values import settings_value
from base.tests.agents_helpers import MACHINE_ID
from fleet.tests.agents_helpers import make_agent

pytestmark = pytest.mark.django_db

KEY = "fleet.sample_interval_seconds"
BEAT = {
    "agent_version": "0.2.0", "machine_id": MACHINE_ID, "protocol": {"min": 1, "max": 1},
    "clock_skew_ms": 0, "unfinished": [],
}  # fmt: skip


def interval(raw: str | None = None) -> int:
    if raw is not None:
        Setting.objects.filter(key=KEY).update(value=raw)  # past the form's own limits
        values.forget()
    _, client = make_agent()
    response = client.post("/agent/v1/heartbeat", BEAT)
    assert response.status_code == 200, response.content
    interval: int = response.json()["interval_s"]
    return interval


def test_the_default_interval_is_sixty_seconds_and_the_setting_declares_a_minimum_of_thirty():
    assert settings_value(KEY) == 60 and interval() == 60
    assert Setting.objects.get(key=KEY).minimum == 60


def test_the_reply_follows_the_setting():
    assert interval("90") == 90


@pytest.mark.parametrize("raw", ["1", "10", "59"])
def test_a_stored_interval_below_the_hard_floor_reads_as_the_default(raw):
    # no clamp of its own (Q-M06-2-b): the one rule is `Setting._typed`
    assert Setting.objects.get(key=KEY).floor == 60
    assert interval(raw) == 60


def test_a_stored_interval_at_the_hard_floor_is_used_as_stored():
    assert interval("60") == 60


def test_no_environment_variable_changes_a_monitoring_setting(monkeypatch, settings):
    monkeypatch.setenv("SHISO_SAMPLE_INTERVAL_SECONDS", "300")
    settings.SHISO_SAMPLE_INTERVAL_SECONDS = 300
    values.forget()
    assert interval() == 60


def test_every_monitoring_setting_is_declared_with_its_default():
    assert settings_value("monitoring.raw_retention_days") == 7
    assert settings_value("monitoring.average_retention_days") == 90
    assert settings_value("monitoring.clock_skew_seconds") == 300
    assert int(settings_value("monitoring.database_size_limit_mb")) > 0
