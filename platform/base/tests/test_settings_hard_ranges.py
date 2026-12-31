"""Settings round 2 (decision 0187, security review B1 B2 M3 L5, one pagination 0162).

The suggested range only warns (0173). Separately each setting has a hard range that is refused on
save with a message naming the limit: time periods at most 100 years, counts at most 1,000,000,
password length at least 8, failed sign-ins at most 100, audit retention at least 365 days,
administrators always need two-step sign-in. A stored value that fails its checks breaks only its
own setting: it reads as the default and the fault is logged with the key.
"""

import json
import logging
import re
from datetime import timedelta
from typing import Any

import pytest
from django.db import DatabaseError
from django.test import Client as WebClient
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts import live_settings
from base.audit.models import AuditEvent
from base.configuration import api as configuration_api
from base.configuration import services, values
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value

from .invitations_grants_helpers import api_as, make_admin, make_user
from .test_settings_by_type import make_env

pytestmark = pytest.mark.django_db

PERIOD_DAYS = 36_500  # 100 years
COUNT_MAX = 1_000_000

# every whole-number setting, by what it measures: the hard ceiling follows from the unit
DAYS = [
    "base.mfa_trust_days", "base.api_token_default_days", "base.api_token_max_days",
    "base.audit_retention_days", "base.system_audit_retention_days",
    "base.error_retention_days", "base.token_retention_days",
    "fleet.operation_retention_days", "fleet.task_output_retention_days",
    "discovery.rescan_retention_days", "monitoring.raw_retention_days",
    "monitoring.average_retention_days", "monitoring.incident_retention_days",
    "mail.notification_retention_days", "source.gone_branch_days",
    "monitoring.delivery_retention_days", "backup.enterprise_notice_days",
    "base.unchangeable_unseen_days", "base.mail_queue_retention_days",
]  # fmt: skip
HOURS = [
    "base.session_max_hours", "base.invite_link_hours", "fleet.approval_valid_hours",
    "monitoring.reminder_interval_hours",
]  # fmt: skip
MINUTES = [
    "base.session_idle_minutes", "fleet.enrollment_link_minutes",
    "discovery.rescan_interval_minutes", "source.longest_fetch_minutes",
    "source.check_interval_minutes",
]  # fmt: skip
SECONDS = [
    "base.login_failed_window_seconds", "fleet.agent_stale_seconds", "fleet.task_ttl_seconds",
    "fleet.sample_interval_seconds", "monitoring.clock_skew_seconds",
]  # fmt: skip
COUNTS = [
    "base.password_min_length", "base.login_failed_attempts", "base.search_rate_per_minute",
    "source.fetches_per_client",
    "base.list_page_size", "base.export_row_limit", "fleet.max_targets_per_operation",
    "monitoring.database_size_limit_mb", "base.mail_max_attempts",
    "source.new_repositories_per_day",
    "mail.attachment_max_mb", "mail.email_max_mb", "mail.email_hourly_limit",
    "source.largest_repository_gb", "source.largest_manifest_mb",
    "source.commits_per_branch", "source.most_branches", "backup.upload_limit",
]  # fmt: skip
UNIT = {
    **{k: ("days", 1) for k in DAYS},
    **{k: ("hours", 24) for k in HOURS},
    **{k: ("minutes", 1440) for k in MINUTES},
    **{k: ("seconds", 86_400) for k in SECONDS},
}
TIMES = [*DAYS, *HOURS, *MINUTES, *SECONDS]
INTS = [*TIMES, *COUNTS]


def cap(key: str) -> int:
    """The hard ceiling the decision allows for `key`, in its own unit."""
    return COUNT_MAX if key in COUNTS else PERIOD_DAYS * UNIT[key][1]


def url(key: str) -> str:
    return f"/api/v1/models/configuration.setting/{Setting.objects.get(key=key).pk}"


def patch(api, key: str, value: str):
    if section := Setting.objects.get(key=key).section:  # it stands with its subject
        field = key.replace(".", "__")
        return api.patch(f"/api/v1/settings/{section}", {field: value}, format="json")
    return api.patch(url(key), {"value": value}, format="json")


def change(key: str, raw: str) -> None:
    services.change(make_user("changer"), Setting.objects.get(key=key), raw)


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


# 0. The tests' cache must not expire inside a test (the 10 s TTL leaked between query counts) --


def test_the_settings_cache_never_expires_inside_a_test():
    assert values.TTL == float("inf")


# 1. Hard ceilings: refused on save, with a clear error ------------------------------------------


def test_every_whole_number_setting_is_classified_here():
    declared = set(Setting.objects.filter(type="int").values_list("key", flat=True))
    assert declared == set(INTS), "a new whole-number setting needs a unit (days, hours, ...)"


@pytest.mark.parametrize("key", INTS)
def test_every_whole_number_setting_has_a_hard_ceiling_within_the_decision(key):
    row = Setting.objects.get(key=key)
    assert row.ceiling is not None, f"{key} has no hard ceiling"
    assert row.ceiling <= cap(key)
    assert row.maximum is not None and row.maximum <= row.ceiling
    assert row.minimum is not None and row.floor <= row.minimum


@pytest.mark.parametrize("key", INTS)
def test_one_above_the_ceiling_is_refused_on_save_saying_the_limit(key):
    row = Setting.objects.get(key=key)
    assert row.ceiling is not None
    too_big = str(row.ceiling + 1)
    with pytest.raises(ValueError, match=f"at most {row.ceiling:,}"):
        services.change(make_user("plain"), row, too_big)
    response = patch(api_as(make_admin("setting-admin")), key, too_big)
    assert response.status_code == 400
    assert f"at most {row.ceiling:,}" in json.dumps(response.json())
    assert row.current == Setting.objects.get(key=key).current
    assert not AuditEvent.objects.filter(action="setting.changed")


@pytest.mark.parametrize("key", INTS)
def test_an_absurd_number_is_refused_not_stored(key):
    api = api_as(make_admin("setting-admin"))
    for raw in ("1" + "0" * 12, "9" * 400):  # the second overflows timedelta and bigint
        assert patch(api, key, raw).status_code == 400
    assert Setting.objects.get(key=key).value is None


@pytest.mark.parametrize("key", INTS)
def test_the_ceiling_itself_is_saved(key):
    row = Setting.objects.get(key=key)
    assert patch(api_as(make_admin("setting-admin")), key, str(row.ceiling)).status_code == 200
    # one that can differ by client or project is read for an environment, which has both
    assert settings_value(key, make_env() if row.levels else None) == row.ceiling


@pytest.mark.parametrize("key", TIMES)
def test_a_time_setting_at_its_ceiling_cannot_overflow_a_date(key):
    unit, _ = UNIT[key]
    row = Setting.objects.get(key=key)
    assert row.ceiling is not None
    assert timezone.now() + timedelta(**{unit: row.ceiling})  # OverflowError if the cap is wrong


def test_a_trusted_browser_period_at_the_ceiling_still_signs_people_in():
    change("base.mfa_trust_days", str(PERIOD_DAYS))
    from base.accounts import trusted_browsers

    assert trusted_browsers.lifetime_days() == PERIOD_DAYS


@pytest.mark.parametrize("key", INTS)
def test_the_suggested_range_stays_inside_the_hard_range_and_is_still_only_a_suggestion(key):
    row = Setting.objects.get(key=key)
    assert row.minimum is not None and row.maximum is not None and row.ceiling is not None
    beyond = row.maximum + 1
    if beyond <= row.ceiling:  # outside the suggestion, inside the hard range: saved and flagged
        change(key, str(beyond))
        assert AuditEvent.objects.get(action="setting.changed").detail["out_of_range"] is True


# 1b. The hard floors that were already decided ---------------------------------------------------


@pytest.mark.parametrize(
    ("key", "refused", "accepted"),
    [
        ("base.password_min_length", "7", "8"),
        ("base.login_failed_attempts", "101", "100"),
        ("base.audit_retention_days", "364", "365"),
    ],
)
def test_the_decided_floors_and_ceilings_are_refused_on_save(key, refused, accepted):
    row = Setting.objects.get(key=key)
    with pytest.raises(ValueError, match=r"at (least|most)"):
        services.change(make_user("plain"), row, refused)
    api = api_as(make_admin("setting-admin"))
    response = patch(api, key, refused)
    assert response.status_code == 400 and re.search(
        r"at (least|most)", json.dumps(response.json())
    )
    assert patch(api, key, accepted).status_code == 200


def test_the_decided_limits_are_data_on_the_rows():
    rows = {k: Setting.objects.get(key=k) for k in ("base.password_min_length",
            "base.login_failed_attempts", "base.audit_retention_days")}  # fmt: skip
    assert rows["base.password_min_length"].floor == 8
    assert rows["base.login_failed_attempts"].ceiling == 100
    assert rows["base.audit_retention_days"].floor == 365


@pytest.mark.parametrize("raw", ["", " ", "developer", "developer,functional_consultant", ","])
def test_the_administrator_role_cannot_be_dropped_from_the_two_step_roles(raw):
    row = Setting.objects.get(key="base.mfa_required_roles")
    with pytest.raises(ValueError, match="administrator"):
        services.change(make_user("plain"), row, raw)
    response = patch(api_as(make_admin("setting-admin")), "base.mfa_required_roles", raw)
    assert response.status_code == 400 and "administrator" in json.dumps(response.json())
    assert settings_value("base.mfa_required_roles") == "administrator"


@pytest.mark.parametrize(
    "raw", ["administrator", "administrator,developer", "developer, administrator"]
)
def test_two_step_roles_that_keep_the_administrator_role_are_saved(raw):
    change("base.mfa_required_roles", raw)
    assert "administrator" in str(settings_value("base.mfa_required_roles"))


# 3. M3: one bad stored value breaks only that setting -------------------------------------------


@pytest.mark.parametrize(
    ("key", "stored", "default"),
    [
        ("base.mfa_trust_days", "-5", 30),
        ("base.mfa_trust_days", "soon", 30),
        ("base.mfa_trust_days", "9" * 400, 30),
        ("base.password_min_length", "1", 8),  # below its floor
        ("base.mfa_trust_enabled", "maybe", False),  # a sensitive switch fails closed
    ],
)
def test_one_bad_stored_value_reads_as_its_default_and_is_reported(caplog, key, stored, default):
    Setting.objects.filter(key=key).update(value=stored)  # as a bad migration or a hand edit would
    forget()
    with caplog.at_level(logging.WARNING):
        assert settings_value(key) == default
    assert key in caplog.text


def test_one_bad_stored_value_does_not_stop_the_other_settings_being_read():
    Setting.objects.filter(key="base.mfa_trust_days").update(value="-5")
    Setting.objects.filter(key="base.list_page_size").update(value="40")
    forget()
    assert settings_value("base.list_page_size") == 40
    assert settings_value("base.session_idle_minutes") == 60
    assert settings_value("base.mfa_trust_days") == 30


def test_a_bad_value_in_one_setting_does_not_break_requests_that_read_the_others():
    Setting.objects.filter(key="base.login_failed_attempts").update(value="-1")
    forget()
    from allauth.account import app_settings

    assert "5/300s/key" in str(app_settings.RATE_LIMITS["login_failed"])
    api = api_as(make_admin("setting-admin"))
    assert api.get("/api/v1/session-limits").status_code == 200
    assert api.get("/api/v1/models/configuration.setting/").status_code == 200


# 4. L5: the trusted-browser switch fails safe ---------------------------------------------------


@pytest.mark.parametrize("stored", ["false", "true"])
def test_the_trusted_browser_switch_is_off_when_the_database_read_fails(monkeypatch, stored):
    from allauth.mfa import app_settings

    change("base.mfa_trust_enabled", stored)

    def broken(key: str):
        raise DatabaseError("the settings table cannot be read")

    monkeypatch.setattr(live_settings, "settings_value", broken)
    assert app_settings.TRUST_ENABLED is False


# 7. base.list_page_size is really read ---------------------------------------------------------


def list_users(api: APIClient, **params: int) -> dict[str, Any]:
    response = api.get("/api/v1/models/accounts.user/", params)
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def test_a_list_returns_as_many_rows_as_base_list_page_size_says():
    for n in range(30):
        make_user(f"person-{n:02d}")
    api = api_as(make_admin("setting-admin"))
    assert len(list_users(api)["results"]) == 25
    change("base.list_page_size", "10")
    assert len(list_users(api)["results"]) == 10
    assert list_users(api)["next"]
    assert len(list_users(api, page_size=15)["results"]) == 15  # an explicit size still wins


def test_the_shell_start_data_carries_base_list_page_size():
    web = WebClient()
    web.force_login(make_user("plain"))

    def start_page_size() -> int:
        html = web.get("/").content.decode()
        raw = re.search(r'<script id="start-data" type="application/json">(.*?)</script>', html)
        assert raw
        return int(json.loads(raw.group(1))["page_size"])

    assert start_page_size() == 25
    change("base.list_page_size", "10")
    assert start_page_size() == 10
    change("base.list_page_size", "77")
    assert start_page_size() == 77


# 8. One way to size a page: no per-list pager --------------------------------------------------


def test_the_settings_list_has_no_pager_of_its_own():
    assert not hasattr(configuration_api, "SettingPagination")
    from base.accounts.lists import ListPagination

    assert configuration_api.SettingViewSet.pagination_class is ListPagination


def test_the_settings_list_pages_like_every_other_list():
    assert Setting.objects.count() > 25
    api = api_as(make_admin("setting-admin"))
    first = api.get("/api/v1/models/configuration.setting/").json()
    assert len(first["results"]) == 25 and first["next"]
    change("base.list_page_size", "10")
    assert len(api.get("/api/v1/models/configuration.setting/").json()["results"]) == 10


# 6 (server side). The Security page gets each range from the store, not from its own source -----

LIMITS = "/api/v1/session-limits"
SESSION_FIELDS = (
    ("idle_minutes", "base.session_idle_minutes"),
    ("max_hours", "base.session_max_hours"),
)


def test_the_session_limits_response_carries_the_suggested_and_hard_range_of_each_field():
    api = api_as(make_admin("setting-admin"))
    for body in (
        api.get(LIMITS).json(),
        api.patch(LIMITS, {"idle_minutes": 30}, format="json").json(),
    ):
        for field, key in SESSION_FIELDS:
            row = Setting.objects.get(key=key)
            assert body["ranges"][field] == {
                "minimum": row.minimum,
                "maximum": row.maximum,
                "floor": row.floor,
                "ceiling": row.ceiling,
                "warning": row.warning_text,
            }


@pytest.mark.parametrize(("field", "key"), SESSION_FIELDS)
def test_the_security_page_api_refuses_beyond_the_hard_ceiling_and_saves_beyond_the_suggestion(
    field, key
):
    api = api_as(make_admin("setting-admin"))
    row = Setting.objects.get(key=key)
    assert row.ceiling is not None and row.maximum is not None
    response = api.patch(LIMITS, {field: row.ceiling + 1}, format="json")
    assert response.status_code == 400 and f"at most {row.ceiling:,}" in json.dumps(response.json())
    assert api.patch(LIMITS, {field: row.maximum + 1}, format="json").status_code == 200
