"""The Settings screen rules (decisions 0171 point 1, 0173, 0174): editing, free values with
suggested ranges, warnings, and the moved values read from the store.

Contract the code must meet (named here so the builder does not guess):
- the detail API of `configuration.Setting` returns `actions.edit` (allowed for an administrator),
  `warning_level` ("" | "range" | "security") and `warning` (text naming the suggested range);
- a `Setting` record has a boolean `sensitive`, declared in data;
- `services.change` raises ValueError only for an impossible value, and writes
  `out_of_range: True` into the `setting.changed` event detail when the value is outside the
  suggested range (an in-range change keeps the detail `{key, old, new}`).
"""

from datetime import timedelta

import pytest
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from base.accounts import services as account_services
from base.accounts import session_timeout
from base.accounts.models import Grant, Role
from base.audit.models import AuditEvent
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tenancy.models import PartnerInstallation

from .invitations_grants_helpers import api_as, make_admin, make_user, make_user_without_two_step

pytestmark = pytest.mark.django_db

IDLE = "base.session_idle_minutes"
PAGE = "base.list_page_size"
SAMPLE = "fleet.sample_interval_seconds"


def url(key: str) -> str:
    return f"/api/v1/models/configuration.setting/{Setting.objects.get(key=key).pk}"


def patch(api, key: str, value: str):
    return api.patch(url(key), {"value": value}, format="json")


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


# 1. The screen offers editing ------------------------------------------------------------------


def test_the_detail_tells_an_administrator_that_editing_is_allowed():
    """The Configuration form shows its edit button only when `actions.edit.allowed` is true; the
    serializer sent no `edit` action at all, so the screen never offered editing."""
    body = api_as(make_admin("setting-admin")).get(url(PAGE)).json()
    assert body["actions"]["edit"] == {"allowed": True}


def test_the_list_rows_carry_the_same_edit_answer():
    rows = api_as(make_admin("setting-admin")).get("/api/v1/models/configuration.setting/").json()
    assert rows["results"] and all(r["actions"]["edit"]["allowed"] for r in rows["results"])


def test_someone_without_the_permission_cannot_read_or_edit():
    api = api_as(make_user("plain"))
    assert api.get(url(PAGE)).status_code in (403, 404)
    assert patch(api, PAGE, "50").status_code in (403, 404)
    assert settings_value(PAGE) == 25


def test_an_edit_through_the_api_is_audited_with_actor_old_and_new():
    admin = make_admin("setting-admin")
    assert patch(api_as(admin), PAGE, "50").status_code == 200
    event = AuditEvent.objects.get(action="setting.changed")
    assert event.actor == admin
    assert event.detail == {"key": PAGE, "old": "25", "new": "50"}


# 2. A value outside the suggested range is saved (0173) ----------------------------------------


@pytest.mark.parametrize(
    ("key", "raw"),
    [("base.mfa_trust_days", "91"), (PAGE, "5"), ("base.audit_retention_days", "5000"),
     ("fleet.agent_stale_seconds", "45"), ("fleet.task_ttl_seconds", "60"),
     ("base.mfa_trust_days", "400")],
)  # fmt: skip
def test_a_value_outside_the_suggested_range_is_saved_and_audited(key, raw):
    row = Setting.objects.get(key=key)
    assert row.minimum is not None and row.maximum is not None
    assert not (row.minimum <= int(raw) <= row.maximum)
    admin = make_admin("setting-admin")
    response = patch(api_as(admin), key, raw)
    assert response.status_code == 200
    assert settings_value(key) == int(raw)
    event = AuditEvent.objects.get(action="setting.changed")
    assert event.detail["new"] == raw and event.detail["out_of_range"] is True


def test_an_in_range_change_has_no_out_of_range_mark():
    services.change(make_user("plain"), Setting.objects.get(key=PAGE), "50")
    assert "out_of_range" not in AuditEvent.objects.get(action="setting.changed").detail


@pytest.mark.parametrize(
    ("key", "raw"),
    [("base.mfa_trust_days", "-5"), ("base.mfa_trust_days", "soon"),
     ("base.mfa_trust_days", ""), (PAGE, "0"), (PAGE, "101"),
     ("base.audit_retention_days", "0"), ("base.mfa_trust_days", "0"),
     ("fleet.agent_stale_seconds", "30"), ("fleet.agent_stale_seconds", "-1"),
     ("fleet.task_ttl_seconds", "0"), ("fleet.task_ttl_seconds", "86401"),
     ("base.mfa_trust_enabled", "maybe")],
)  # fmt: skip
def test_only_an_impossible_value_is_refused(key, raw):
    with pytest.raises(ValueError):
        services.change(make_user("plain"), Setting.objects.get(key=key), raw)
    assert patch(api_as(make_admin("setting-admin")), key, raw).status_code == 400
    assert not AuditEvent.objects.filter(action="setting.changed")


def test_the_form_labels_say_suggested():
    body = api_as(make_admin("setting-admin")).get(url(PAGE)).json()
    assert (body["minimum"], body["maximum"]) == (10, 100)
    form = _form_xml()
    assert 'string="Suggested minimum"' in form and 'string="Suggested maximum"' in form
    assert 'string="Lowest"' not in form and 'string="Highest"' not in form


def _form_xml() -> str:
    from pathlib import Path

    return (
        Path(__file__).resolve().parents[1] / "configuration/views/configuration_setting_views.xml"
    ).read_text(encoding="utf-8")


# 3. Warnings ----------------------------------------------------------------------------------


def test_an_in_range_value_has_no_warning():
    body = patch(api_as(make_admin("setting-admin")), PAGE, "50").json()
    assert (body["warning_level"], body["warning"]) == ("", "")


def test_a_plain_setting_outside_its_range_warns_with_the_range():
    body = patch(api_as(make_admin("setting-admin")), PAGE, "5").json()
    assert body["warning_level"] == "range"
    assert "10" in body["warning"] and "100" in body["warning"]


def test_a_security_setting_outside_its_range_warns_more_strongly():
    api = api_as(make_admin("setting-admin"))
    trust = "base.mfa_trust_days"  # a security setting with a range, still on Configuration
    assert Setting.objects.get(key=trust).sensitive is True
    assert Setting.objects.get(key=PAGE).sensitive is False
    strong = patch(api, trust, "500").json()
    assert strong["warning_level"] == "security"
    assert "1 to 90" in strong["warning"]
    plain = patch(api, PAGE, "5").json()
    assert strong["warning"] != plain["warning"]
    # the warning is a property of the stored value, so a later read shows it too
    assert api.get(url(trust)).json()["warning_level"] == "security"


# 5.1 Session limits live in the store -----------------------------------------------------------


def test_the_installation_no_longer_holds_the_session_limits():
    names = {f.name for f in PartnerInstallation._meta.get_fields()}
    assert not names & {"idle_timeout_minutes", "max_session_hours"}


def test_the_timeout_middleware_reads_the_store():
    admin = make_admin("setting-admin")
    assert session_timeout.limits_seconds() == (60 * 60, 12 * 3600)
    services.change(admin, Setting.objects.get(key=IDLE), "10")
    services.change(admin, Setting.objects.get(key="base.session_max_hours"), "30")  # outside 1-24
    assert session_timeout.limits_seconds() == (10 * 60, 30 * 3600)


def test_the_security_page_edits_the_limits_through_the_store():
    admin = make_admin("setting-admin")
    api = api_as(admin)
    body = api.patch("/api/v1/session-limits", {"idle_minutes": 3, "max_hours": 48}, format="json")
    assert body.status_code == 200  # outside 5-120 and 1-24: suggestions only
    assert (settings_value(IDLE), settings_value("base.session_max_hours")) == (3, 48)
    keys = {e.detail["key"] for e in AuditEvent.objects.filter(action="setting.changed")}
    assert keys == {IDLE, "base.session_max_hours"}
    assert not AuditEvent.objects.filter(action="session_limits.changed")
    response = api.patch("/api/v1/session-limits", {"idle_minutes": 0}, format="json")
    assert response.status_code == 400
    assert api_as(make_user("plain")).get("/api/v1/session-limits").status_code == 404


def test_the_security_page_also_shows_the_trusted_browser_days():
    services.change(make_user("p"), Setting.objects.get(key="base.mfa_trust_days"), "45")
    body = api_as(make_admin("setting-admin")).get("/api/v1/session/trusted-browsers").json()
    assert body["days"] == 45


# 5.2 The sample interval is the one technical limit ---------------------------------------------


@pytest.mark.parametrize("raw", ["0", "30", "59", "3601", "99999", "-60", "often"])
def test_the_sample_interval_refuses_values_outside_60_to_3600(raw):
    with pytest.raises(ValueError):
        services.change(make_user("plain"), Setting.objects.get(key=SAMPLE), raw)
    assert patch(api_as(make_admin("setting-admin")), SAMPLE, raw).status_code == 400
    assert settings_value(SAMPLE) == 60


@pytest.mark.parametrize("raw", ["60", "900", "3600"])
def test_the_sample_interval_accepts_60_to_3600_even_beyond_the_suggestion(raw):
    services.change(make_user("plain"), Setting.objects.get(key=SAMPLE), raw)
    assert settings_value(SAMPLE) == int(raw)


# 5.5 The third-party readers apply a change without a restart -----------------------------------


def change(key: str, raw: str) -> None:
    services.change(make_user("changer"), Setting.objects.get(key=key), raw)


def test_the_trusted_browser_period_and_switch_apply_at_once():
    from allauth.mfa import app_settings

    assert app_settings.TRUST_COOKIE_AGE == timedelta(days=30) and app_settings.TRUST_ENABLED
    change("base.mfa_trust_days", "7")
    assert app_settings.TRUST_COOKIE_AGE == timedelta(days=7)
    change("base.mfa_trust_enabled", "false")
    assert app_settings.TRUST_ENABLED is False


def test_the_minimum_password_length_applies_at_once():
    thirteen = "Zx9-qvwk-r3mt"  # 13 characters, not common, not numeric
    validate_password(thirteen)
    with pytest.raises(ValidationError):
        validate_password("Zx9-qvw")  # 7 characters: below the default 8
    change("base.password_min_length", "20")
    with pytest.raises(ValidationError) as error:
        validate_password(thirteen)
    assert "20" in str(error.value)
    change("base.password_min_length", "10")  # 8 is the lowest it can be set to (0187)
    with pytest.raises(ValidationError):
        validate_password("Zx9-qvwkr")  # 9 characters
    validate_password("Zx9-qvwkr3")


def test_the_failed_sign_in_limit_applies_at_once():
    from allauth.account import app_settings

    assert "5/300s/key" in str(app_settings.RATE_LIMITS["login_failed"])
    change("base.login_failed_attempts", "7")
    change("base.login_failed_window_seconds", "120")
    assert "7/120s/key" in str(app_settings.RATE_LIMITS["login_failed"])


# 5.7 Two-step roles: one setting, checked against the real roles --------------------------------


def test_the_two_step_setting_asks_everyone_by_default():
    assert settings_value("base.mfa_required_roles") == "everyone"


def test_the_two_step_roles_setting_decides_who_must_enrol():
    change("base.mfa_required_roles", "administrator")
    developer = make_user_without_two_step("dev")
    Grant.objects.create(user=developer, role=Role.objects.get(key="developer"))
    assert not account_services.mfa_enrolment_required(developer)
    change("base.mfa_required_roles", "administrator,developer")
    assert account_services.mfa_enrolment_required(developer)


@pytest.mark.parametrize("raw", ["administrator,nosuchrole", "nosuchrole"])
def test_the_two_step_roles_are_checked_against_the_real_role_codes(raw):
    with pytest.raises(ValueError, match="nosuchrole"):
        services.change(make_user("plain"), Setting.objects.get(key="base.mfa_required_roles"), raw)
    assert (
        api_as(make_admin("a"))
        .patch(url("base.mfa_required_roles"), {"value": raw}, format="json")
        .status_code
        == 400
    )
    assert settings_value("base.mfa_required_roles") == "everyone"


def test_known_role_codes_are_accepted_with_spaces():
    change("base.mfa_required_roles", "administrator, developer")
    assert settings_value("base.mfa_required_roles") in (
        "administrator, developer",
        "administrator,developer",
    )


# 7. The trusted-browser text shows the setting --------------------------------------------------


def test_the_trusted_browsers_list_reports_the_days_from_the_setting():
    admin = make_admin("setting-admin")
    api = api_as(admin)
    assert api.get("/api/v1/session/trusted-browsers").json()["days"] == 30
    change("base.mfa_trust_days", "45")
    assert api.get("/api/v1/session/trusted-browsers").json()["days"] == 45
