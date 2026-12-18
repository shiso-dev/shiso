"""The re-scan interval reader uses the stored value, and falls back to the setting's default when
the stored value is bad (decision 0187 point 2)."""

from datetime import timedelta

import pytest

from base.configuration.models import Setting
from base.configuration.values import forget
from discovery.observation import rescan_interval, rescan_stale_after

pytestmark = pytest.mark.django_db

KEY = "discovery.rescan_interval_minutes"


def store(value: str) -> None:
    Setting.objects.filter(key=KEY).update(value=value)
    forget()


def test_the_rescan_interval_is_discovery_rescan_interval_minutes():
    store("20")
    assert rescan_interval() == timedelta(minutes=20)
    assert rescan_stale_after() == timedelta(minutes=60)  # three missed re-scans


@pytest.mark.parametrize("bad", ["soon", "-5", "0", "9" * 400, ""])
def test_the_rescan_interval_falls_back_to_its_default_when_the_stored_value_is_bad(bad):
    store(bad)
    assert rescan_interval() == timedelta(minutes=int(Setting.objects.get(key=KEY).default))
