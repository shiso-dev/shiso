"""The history of an incident names who took it over to everybody the page itself names them to."""

import pytest

from base.accounts.models import User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as
from tests import chatter_world as cw

from .test_take_over_incidents import LIST, incidents, person, take

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("reader", ("who-took-it", "colleague"))
def test_the_history_names_who_took_it(world, reader):
    taker = person("omar.farooq", "developer", client=world.a)
    User.objects.filter(pk=taker.pk).update(first_name="Omar", last_name="Farooq")
    colleague = person("colleague", "developer", client=world.a)
    row = incidents(world)["staging"]
    assert take(taker, row) == 200
    api = api_as(taker if reader == "who-took-it" else colleague)
    entries = api.get(cw.url(row, "messages")).json()["results"]
    named = [
        change["new"]
        for entry in entries
        for change in entry["changes"]
        if change["label"] == "Acknowledged by"
    ]
    page = api.get(f"{LIST}{row.pk}").json()
    assert named == [page["acknowledged_by_name"]]
    assert named == ["Omar Farooq"]
