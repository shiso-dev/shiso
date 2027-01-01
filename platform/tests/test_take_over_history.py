"""The history of an incident names who took it over to everybody the page itself names them to."""

import json

import pytest
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts.models import User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from mail.access import chatter_api
from mail.models import TrackingValue
from mail.rendering import HIDDEN, Renderer
from monitoring.tests.test_take_over_incidents import LIST, incidents, person, take
from tests import chatter_world as cw

pytestmark = pytest.mark.django_db


def request_of(user: User) -> Request:
    request = Request(APIRequestFactory().get("/"))
    request.user = user
    return request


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


def test_the_list_and_the_form_show_who_took_it_and_when():
    shown = api_as(make_admin()).get("/api/v1/views/monitoring.incident").json()
    assert "acknowledged_by_name" in [n["field"] for n in shown["list"]["children"]]
    assert '"field": "acknowledged_at"' in json.dumps(shown["form"])


def test_a_reader_who_is_not_sent_the_name_reads_their_own_only(world):
    taker = person("omar", "developer", client=world.a)
    colleague = person("colleague", "developer", client=world.a)
    value = TrackingValue(field="acknowledged_by", field_type="link", new=str(taker.pk))
    for reader, read in ((colleague, HIDDEN), (taker, "omar")):
        renderer = Renderer(chatter_api("monitoring.Incident"), request_of(reader), [])
        renderer.readable = set()  # as if this reader were not sent `acknowledged_by_name`
        assert renderer.linked_names([value], reader) == {("acknowledged_by", str(taker.pk)): read}
