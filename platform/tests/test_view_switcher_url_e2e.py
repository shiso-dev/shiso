"""The view switcher and the URL (decision 0172): `?view=card|list` wins when present, the
saved per-action choice is only the default, `view_mode` order sets the default view, and a stale
stored route never blocks a later switch."""

import re

import pytest
from playwright.sync_api import expect

from base.accounts.models import InterfacePreference
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def pressed(page, name: str):
    return page.get_by_role("button", name=name, exact=True)


def test_the_url_view_wins_over_the_remembered_choice_and_switching_writes_it(
    page, live_server, ui_world
):
    admin = ui_world["users"]["administrator"]
    InterfacePreference.objects.update_or_create(
        user=admin, defaults={"action_views": {"/projects": "card"}}
    )
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    expect(pressed(page, "List")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main [data-grid=cards]")).to_have_count(0)

    pressed(page, "Cards").click()
    expect(page).to_have_url(re.compile("view=card"))
    expect(page.locator("main [data-grid=cards]")).to_have_count(1)


def test_the_first_view_mode_entry_is_the_default_view(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/clients")  # view_mode starts with list
    settled(page)
    expect(pressed(page, "List")).to_have_attribute("aria-pressed", "true")
    expect(pressed(page, "Cards")).to_have_attribute("aria-pressed", "false")
    page.goto(f"{live_server.url}/projects")  # view_mode starts with card
    settled(page)
    expect(pressed(page, "Cards")).to_have_attribute("aria-pressed", "true")


def test_a_stale_stored_route_does_not_block_a_later_switch(page, live_server, ui_world):
    admin = ui_world["users"]["administrator"]
    InterfacePreference.objects.update_or_create(
        user=admin, defaults={"action_views": {"/gone": "card"}}
    )
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/projects")
    settled(page)
    pressed(page, "List").click()
    settled(page)
    expect(pressed(page, "List")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("alertdialog")).to_have_count(0)
    page.reload()
    settled(page)
    expect(pressed(page, "List")).to_have_attribute("aria-pressed", "true")  # it was saved
