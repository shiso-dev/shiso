"""The Attention search (JITFIX): it matches the item name and the status wording."""

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin

from .alerts_helpers import make_incident
from .test_open_incidents_on_attention import rows

pytestmark = pytest.mark.django_db


def test_the_search_matches_the_item_name_and_the_status_wording(world):
    make_incident(environment=world.envs["A1-stg"], subject="Billing down")
    make_incident(environment=world.envs["A2-stg"], subject="Mail down")
    boss = make_admin("boss")
    assert [row["label"] for row in rows(boss, "&search=billing")] == ["Billing down"]
    by_status = rows(boss, "&search=OPEN INCIDENT")
    assert {row["label"] for row in by_status} == {"Billing down", "Mail down"}
    assert {row["status"] for row in by_status} == {"Open incident"}
    assert rows(boss, "&search=no-such-item") == []
