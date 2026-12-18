"""The search rate setting applies at once. It lives here, not in base/tests: global search is a
project-level view that reaches discovery and fleet, which base must not import."""

import pytest

from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.invitations_grants_helpers import make_user
from shiso.search import SearchThrottle

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


def test_the_search_rate_applies_at_once():
    assert SearchThrottle().get_rate() == "60/min"
    services.change(
        make_user("changer"), Setting.objects.get(key="base.search_rate_per_minute"), "100"
    )
    assert SearchThrottle().get_rate() == "100/min"
