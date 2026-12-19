"""The trust route is added once while allauth's URLs load, but its switch is a live setting: the
route exists whatever the switch holds then (otherwise a worker that loaded the URLs with the
switch off fails every later sign-in with `NoReverseMatch: mfa_trust`)."""

import pytest
from allauth.mfa import app_settings as mfa_app_settings

from base.accounts.live_settings import registering_urls
from base.configuration.models import Setting
from base.configuration.values import forget


@pytest.mark.django_db
def test_the_trust_route_is_added_while_the_switch_is_off_and_the_stage_still_obeys_it():
    Setting.objects.filter(key="base.mfa_trust_enabled").update(value="false")
    forget()
    assert mfa_app_settings._TRUST_STAGE_ENABLED is False
    with registering_urls():
        assert mfa_app_settings._TRUST_STAGE_ENABLED is True
    assert mfa_app_settings._TRUST_STAGE_ENABLED is False
