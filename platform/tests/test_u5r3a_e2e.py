"""U5r3a in the built browser app: prefetch on hover and focus (one background request, the
record opens without a skeleton) and an optimistic change that a refusal puts back."""

import re

import pytest
from playwright.sync_api import Page, Request, Route, expect

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
PROJECT_API = re.compile(r"/api/v1/models/tenancy.project/\d+$")


def count_record_reads(page: Page) -> list[str]:
    seen: list[str] = []

    def note(request: Request) -> None:
        if PROJECT_API.search(request.url):
            seen.append(request.headers.get("x-shiso-background", ""))

    page.on("request", note)
    return seen


def test_hovering_a_list_row_reads_the_record_once_and_opening_it_is_instant(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects")
    settled(page)
    page.get_by_role("button", name="List", exact=True).click()
    settled(page)
    seen = count_record_reads(page)
    link = page.get_by_role("grid").get_by_role("link").first
    name = link.inner_text()
    link.hover()
    page.wait_for_timeout(400)
    assert seen == ["1"], "one read, marked as background"
    link.click()
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    # the record stands at once; only its chatter, which nothing prefetches, may still be read
    expect(page.locator("[aria-busy=true]")).to_have_count(0)
    assert seen == ["1"], "opening used the prefetched data"


def test_focusing_a_card_reads_the_record_once_and_opening_it_is_instant(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects")
    settled(page)
    seen = count_record_reads(page)
    card = page.get_by_role("list", name="Projects").get_by_role("link").first
    name = card.inner_text().splitlines()[0]
    card.focus()
    page.wait_for_timeout(400)
    assert seen == ["1"]
    card.press("Enter")
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    assert seen == ["1"]


def test_a_refused_view_choice_shows_the_old_choice_again_and_the_dialog(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])

    def refuse(route: Route) -> None:
        if route.request.method == "PATCH":
            route.fulfill(status=403, json={"detail": "Preferences are locked."})
        else:
            route.continue_()

    page.route("**/api/v1/interface-preferences", refuse)
    page.goto(f"{live_server.url}/projects")
    settled(page)
    switch = page.get_by_role("group", name="View", exact=True)
    switch.get_by_role("button", name="List", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Preferences are locked.")
    expect(switch.get_by_role("button", name="Cards", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(switch.get_by_role("button", name="List", exact=True)).to_have_attribute(
        "aria-pressed", "false"
    )
