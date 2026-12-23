"""After a shorter "Trust a browser for (days)" the list shows the date that counts, and a browser
that is asked for the code again is no longer in it."""

from datetime import datetime, timedelta

import pytest
from django.utils import timezone

from base.accounts.models import TrustedBrowser
from base.configuration import services
from base.configuration.models import Setting
from base.tests.invitations_grants_helpers import api_as, make_user

pytestmark = pytest.mark.django_db

LIST = "/api/v1/session/trusted-browsers"


def trusted_for(days: int) -> None:
    row = Setting.objects.get(key="base.mfa_trust_days")
    services.change(make_user(f"changer{days}"), row, str(days))


def ends(api) -> list[timedelta]:
    """How long after it was trusted each listed browser's trust ends."""
    return [
        datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["created_at"])
        for row in api.get(LIST).json()["browsers"]
    ]


def test_the_list_shows_the_end_by_the_shorter_life_and_drops_what_is_past_it():
    user = make_user("person")
    now = timezone.now()
    for days in (5, 20):
        row = TrustedBrowser.objects.create(
            user=user, token_hash=str(days), label="Chrome", expires_at=now + timedelta(days=30)
        )
        since = now - timedelta(days=days)
        TrustedBrowser.objects.filter(pk=row.pk).update(
            created_at=since, expires_at=since + timedelta(days=30)
        )
    api = api_as(user)
    assert ends(api) == [timedelta(days=30)] * 2
    trusted_for(10)
    assert ends(api) == [timedelta(days=10)]  # the other one ended ten days ago
    trusted_for(60)
    assert ends(api) == [timedelta(days=30)] * 2  # a longer life counts for new ones only
