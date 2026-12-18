"""U5q carry-ins from the U5c2c review, in the built browser app."""

import re

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Client, Project
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_a_deep_link_names_the_prefilled_client(page, live_server, ui_world):
    client = Client.objects.get(slug="u4a-acme")
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/new?client={client.pk}")
    settled(page)
    expect(page.get_by_role("combobox", name="Client", exact=True)).to_have_value(client.name)
    page.get_by_role("textbox", name="Name", exact=True).fill("From a deep link")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url(re.compile(r".*/projects/\d+(\?.*)?$"))
    assert Project.objects.get(name="From a deep link").client == client
