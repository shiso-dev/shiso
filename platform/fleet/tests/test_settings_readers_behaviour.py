"""Each reader of a fleet setting uses the stored value, and falls back to the setting's default
when the stored value is bad (decision 0187 point 2)."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from base.configuration.models import Setting
from base.configuration.values import forget
from fleet.agents.models.enrollment_token import _token_expiry
from fleet.agents.services import is_live, stale_after
from fleet.operations.models.approval import approval_lifetime
from fleet.operations.services import canonical_targets

pytestmark = pytest.mark.django_db

BAD = ["soon", "-5", "0", "9" * 400, ""]


def store(key: str, value: str) -> None:
    Setting.objects.filter(key=key).update(value=value)
    forget()


def default_of(key: str) -> int:
    return int(Setting.objects.get(key=key).default)


def targets(n: int) -> list[dict[str, object]]:
    return [{"type": "host", "id": i} for i in range(1, n + 1)]


def test_an_operation_takes_at_most_fleet_max_targets_per_operation():
    store("fleet.max_targets_per_operation", "3")
    assert len(canonical_targets(targets(3))) == 3
    with pytest.raises(ValidationError, match="1 to 3"):
        canonical_targets(targets(4))


@pytest.mark.parametrize("bad", BAD)
def test_the_target_limit_falls_back_to_its_default_when_the_stored_value_is_bad(bad):
    store("fleet.max_targets_per_operation", bad)
    limit = default_of("fleet.max_targets_per_operation")
    assert len(canonical_targets(targets(limit))) == limit
    with pytest.raises(ValidationError, match=f"1 to {limit}"):
        canonical_targets(targets(limit + 1))


def test_an_approval_is_valid_for_fleet_approval_valid_hours():
    store("fleet.approval_valid_hours", "6")
    assert approval_lifetime() == timedelta(hours=6)


@pytest.mark.parametrize("bad", BAD)
def test_an_approval_falls_back_to_the_default_hours_when_the_stored_value_is_bad(bad):
    store("fleet.approval_valid_hours", bad)
    assert approval_lifetime() == timedelta(hours=default_of("fleet.approval_valid_hours"))


def minutes_until_expiry() -> float:
    return (_token_expiry() - timezone.now()).total_seconds() / 60


def test_an_enrolment_link_lasts_fleet_enrollment_link_minutes():
    store("fleet.enrollment_link_minutes", "7")
    assert 6.9 < minutes_until_expiry() <= 7


@pytest.mark.parametrize("bad", BAD)
def test_an_enrolment_link_falls_back_to_its_default_when_the_stored_value_is_bad(bad):
    store("fleet.enrollment_link_minutes", bad)
    default = default_of("fleet.enrollment_link_minutes")
    assert default - 0.1 < minutes_until_expiry() <= default


def test_an_agent_is_stale_after_fleet_agent_stale_seconds():
    store("fleet.agent_stale_seconds", "40")
    now = timezone.now()
    assert stale_after() == timedelta(seconds=40)
    assert is_live(now - timedelta(seconds=39), now) and not is_live(
        now - timedelta(seconds=41), now
    )


@pytest.mark.parametrize("bad", BAD)
def test_staleness_falls_back_to_its_default_when_the_stored_value_is_bad(bad):
    store("fleet.agent_stale_seconds", bad)
    assert stale_after() == timedelta(seconds=default_of("fleet.agent_stale_seconds"))
