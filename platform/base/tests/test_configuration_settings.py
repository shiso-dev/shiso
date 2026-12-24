"""The Setting store (assumed option C): declared in data, read with one function."""

import re

import pytest
from django.core.management import call_command

from base.audit.models import AuditEvent
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import UnknownSetting, forget, settings_value

from .invitations_grants_helpers import api_as, make_admin, make_user

pytestmark = pytest.mark.django_db
KEY = "discovery.rescan_retention_days"
# `token` alone is a secret; `api_token_default_days` is a lifetime, not a token
SECRET_LOOKING = re.compile(
    r"password(?!_min_length)|passwd|secret|token(?!_(default|max)_days)|api_?key|private_?key|credential",
    re.I,
)

NOT_A_SECRET = {
    "base.token_retention_days",  # a period, not a token
    "base.password_leak_check",  # on or off, not a password
}


def test_a_declared_setting_reads_its_default_typed():
    assert settings_value(KEY) == 30
    assert settings_value("base.error_retention_days") == 30


def test_an_unknown_key_raises():
    with pytest.raises(UnknownSetting):
        settings_value("base.no_such_setting")


def test_a_change_applies_at_once_and_is_audited():
    admin = make_admin("setting-admin")
    assert settings_value(KEY) == 30  # fills the cache
    services.change(admin, Setting.objects.get(key=KEY), "45")
    assert settings_value(KEY) == 45
    event = AuditEvent.objects.get(action="setting.changed")
    assert event.detail == {"key": KEY, "old": "30", "new": "45"}


def test_a_value_that_cannot_work_is_refused():
    """Only the wrong type or a count that cannot work (0173); a big value is only unusual."""
    row, person = Setting.objects.get(key=KEY), make_user("plain")
    for raw in ("0", "-3", "many", ""):
        with pytest.raises(ValueError):
            services.change(person, row, raw)
    assert settings_value(KEY) == 30 and not AuditEvent.objects.filter(action="setting.changed")


def test_only_an_administrator_changes_it_through_the_api():
    row = Setting.objects.get(key=KEY)
    url = f"/api/v1/models/configuration.setting/{row.pk}"
    api = api_as(make_admin("setting-admin"))
    assert api.get(url).json()["current"] == "30"
    assert api.patch(url, {"value": "60"}, format="json").status_code == 200
    assert settings_value(KEY) == 60
    assert api.patch(url, {"value": "0"}, format="json").status_code == 400
    assert api.patch(url, {"key": "x"}, format="json").status_code == 400
    assert api_as(make_user("plain")).patch(url, {"value": "5"}, format="json").status_code in (
        403,
        404,
    )
    assert settings_value(KEY) == 60


def test_no_declared_key_looks_like_a_secret():
    """Secrets belong in the vault, never in a setting (the screen would show them)."""
    keys = [s.key for s in Setting.objects.all() if s.key not in NOT_A_SECRET]
    assert [key for key in keys if SECRET_LOOKING.search(key)] == []


def test_the_prune_command_default_comes_from_the_setting(capsys):
    services.change(make_user("plain"), Setting.objects.get(key="base.error_retention_days"), "7")
    call_command("prune", "prune_server_errors", "--dry-run")
    assert "older than 7 days" in capsys.readouterr().out


@pytest.fixture(autouse=True)
def _fresh_cache():
    """A rolled-back test fires no save signal, so the cache would carry its values on."""
    forget()
    yield
    forget()
