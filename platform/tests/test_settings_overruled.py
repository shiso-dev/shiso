"""Where another setting overrules this one, the screen says so and names the other. It warns on
both settings of the pair, whichever was changed, and never refuses."""

import pytest
from django.apps import apps

from base.configuration import services as configuration
from base.configuration.models import Setting
from base.tests.invitations_grants_helpers import api_as, make_admin

pytestmark = pytest.mark.django_db

# the setting, the one that overrules it, a value of the first above the second
PAIRS = [
    ("base.system_audit_retention_days", "base.audit_retention_days", "500"),
    ("base.api_token_default_days", "base.api_token_max_days", "366"),
]


def url(key: str) -> str:
    return f"/api/v1/models/configuration.setting/{Setting.objects.get(key=key).pk}"


@pytest.mark.parametrize(("key", "by", "above"), PAIRS)
def test_both_settings_of_a_pair_name_the_other_one(key, by, above):
    api = api_as(make_admin("setting-admin"))
    row, other = Setting.objects.get(key=key), Setting.objects.get(key=by)
    assert [api.get(url(each)).json()["warning"] for each in (key, by)] == ["", ""]
    entered = api.patch(url(key), {"value": above}, format="json")
    assert entered.status_code == 200
    assert other.label in entered.json()["warning"]
    assert row.label in api.get(url(by)).json()["warning"]
    level = api.patch(url(key), {"value": other.current}, format="json")
    assert level.status_code == 200 and other.label not in level.json()["warning"]
    assert row.label not in api.get(url(by)).json()["warning"]


def test_each_side_says_the_others_value_and_what_counts():
    api = api_as(make_admin("setting-admin"))
    key, by, above = PAIRS[0]
    longer = api.patch(url(key), {"value": above}, format="json").json()["warning"]
    row, other = Setting.objects.get(key=key), Setting.objects.get(key=by)
    assert longer.endswith(  # after the one about the suggested range
        f'Longer than "{other.label}" ({other.current}), so the other one counts. '
        "Shorten this one or lengthen the other."
    )
    shorter = api.get(url(by)).json()["warning"]
    assert shorter == f'Shorter than "{row.label}" (500), so this one counts for both.'


def test_lowering_the_other_setting_warns_too():
    api = api_as(make_admin("setting-admin"))
    lowered = api.patch(url("base.api_token_max_days"), {"value": "60"}, format="json")
    assert lowered.status_code == 200
    assert "API tokens last by default (days)" in lowered.json()["warning"]


def test_the_warning_about_the_suggested_range_stays_beside_it():
    api = api_as(make_admin("setting-admin"))
    body = api.patch(url("base.api_token_default_days"), {"value": "400"}, format="json").json()
    assert body["warning_level"] == "security"
    assert "suggested range (30 to 365)" in body["warning"]
    assert "API tokens last at most (days)" in body["warning"]


def test_a_module_that_starts_again_adds_no_second_pair():
    before = list(configuration.OVERRULED)
    apps.get_app_config("audit").ready()
    assert configuration.OVERRULED == before
