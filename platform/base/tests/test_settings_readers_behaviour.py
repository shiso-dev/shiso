"""Each reader of a base setting uses the stored value, and falls back to the setting's default
when the stored value is bad (decision 0187 point 2). Written against the behaviour, not the code:
the value is stored the way a shell would, and the thing the setting controls is observed."""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.accounts import services
from base.accounts.models import AccountToken
from base.accounts.models.api_token import token_lifetimes
from base.configuration.models import Setting
from base.configuration.values import forget

from .invitations_grants_helpers import make_user

pytestmark = pytest.mark.django_db

BAD = ["soon", "-5", "0", "9" * 400, ""]


def store(key: str, value: str) -> None:
    Setting.objects.filter(key=key).update(value=value)
    forget()


def default_of(key: str) -> int:
    return int(Setting.objects.get(key=key).default)


def invite_lifetime() -> timedelta:
    user = make_user("invitee")
    before = timezone.now()
    services.issue_token(user, AccountToken.Purpose.INVITE)
    token = AccountToken.objects.filter(user=user).latest("pk")
    return token.expires_at - before


def close_to(actual: timedelta, expected: timedelta) -> bool:
    return abs(actual - expected) < timedelta(minutes=1)


def test_an_invitation_lasts_base_invite_link_hours():
    store("base.invite_link_hours", "5")
    assert close_to(invite_lifetime(), timedelta(hours=5))


@pytest.mark.parametrize("bad", BAD)
def test_an_invitation_falls_back_to_the_default_hours_when_the_stored_value_is_bad(bad):
    store("base.invite_link_hours", bad)
    assert close_to(invite_lifetime(), timedelta(hours=default_of("base.invite_link_hours")))


def test_api_tokens_last_the_stored_default_and_never_beyond_the_stored_longest():
    store("base.api_token_default_days", "10")
    store("base.api_token_max_days", "20")
    assert token_lifetimes() == (timedelta(days=10), timedelta(days=20))
    store("base.api_token_default_days", "30")
    assert token_lifetimes() == (timedelta(days=20), timedelta(days=20))  # capped at the longest


@pytest.mark.parametrize("key", ["base.api_token_default_days", "base.api_token_max_days"])
@pytest.mark.parametrize("bad", BAD)
def test_an_api_token_period_falls_back_to_its_default_when_the_stored_value_is_bad(key, bad):
    store(key, bad)
    default, longest = (
        default_of("base.api_token_default_days"),
        default_of("base.api_token_max_days"),
    )
    assert token_lifetimes() == (timedelta(days=min(default, longest)), timedelta(days=longest))
