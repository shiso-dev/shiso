"""Decision 0175 in the built browser app: moving from a list to a record keeps the list on
screen, shows the small "Loading…" badge after a delay, then swaps in one step."""

import re
from datetime import datetime, timedelta

import pytest
from playwright.sync_api import Page, Route, expect

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
PROJECT_API = re.compile(r"/api/v1/models/tenancy.project/\d+")


def test_opening_a_record_keeps_the_list_then_swaps_it_in_one_step(
    page: Page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.clock.install()
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    link = page.get_by_role("grid").get_by_role("link").first
    name = link.inner_text()
    rows_before = page.get_by_role("grid").get_by_role("row").count()
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()

    # Hold the request instead of sleeping in the handler: a sleeping handler blocks Playwright.
    held: list[Route] = []
    page.route(PROJECT_API, lambda route: held.append(route))
    # The page's clock stands still and moves only as told, so a slow machine cannot miss the delay.
    now = datetime.fromtimestamp(page.evaluate("Date.now()") / 1000)
    page.clock.pause_at(now + timedelta(seconds=1))
    link.click()
    expect(page.locator("[aria-busy=true]")).not_to_have_count(0)
    # Inside the delay: the list is still there and no badge yet.
    page.clock.run_for(200)
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    assert page.get_by_role("grid").get_by_role("row").count() == rows_before
    assert page.get_by_role("status").filter(has_text="Loading…").count() == 0
    assert page.locator("[aria-busy=true]").count() >= 1
    # After about 250 ms the badge shows, and the list is still there.
    page.clock.run_for(100)
    badge = page.get_by_role("status").filter(has_text="Loading…")
    expect(badge).to_be_visible(timeout=1000)
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    assert page.locator("[data-skeleton]").count() == 0
    page.clock.resume()
    # Release the held requests before removing the handler: unroute would release them itself.
    for route in held:
        route.continue_()
    page.unroute(PROJECT_API)
    # Then the record replaces the list in one step.
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible(timeout=10000)
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_have_count(0)
    expect(badge).to_have_count(0)
    expect(page.locator("[aria-busy=true]")).to_have_count(0)
