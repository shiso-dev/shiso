"""The view switcher in the built browser app (decision 0172): a model with card and list views
offers both, switching does not reload the page, and the choice is kept for that action."""

import pytest
from playwright.sync_api import expect

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_switching_between_cards_and_list_keeps_the_page_and_is_remembered(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    cards = page.locator("main [data-grid=cards]")
    page.goto(f"{live_server.url}/projects")
    settled(page)
    expect(page.get_by_role("button", name="Cards", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )  # the first view_mode entry is the default
    expect(cards).to_have_count(1)

    page.evaluate("window.__same_page = true")
    page.get_by_role("button", name="List", exact=True).click()
    expect(cards).to_have_count(0)
    expect(page.get_by_role("button", name="List", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    assert page.evaluate("window.__same_page") is True  # no full reload

    page.reload()
    settled(page)
    expect(cards).to_have_count(0)  # the choice is remembered for this action
    expect(page.get_by_role("button", name="List", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )

    page.goto(f"{live_server.url}/hosts")  # another action keeps its own default
    settled(page)
    expect(page.get_by_role("button", name="Cards", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )

    page.get_by_role("button", name="Cards", exact=True).click()
    page.goto(f"{live_server.url}/projects")
    settled(page)
    expect(cards).to_have_count(0)  # still the list: the hosts choice did not touch projects


def card_and_list_routes(page, live_server) -> list[str]:
    """Every route whose action offers both card and list, read from the navigation and views
    API (menu items and the routes that open inside them)."""
    base = live_server.url
    tree = page.request.get(f"{base}/api/v1/navigation?version=2").json()
    routes: list[str] = []
    for app in tree["apps"]:
        for item in app["items"]:
            routes += [item["route"], *item["action"].get("child_routes", [])]
    found = []
    for route in dict.fromkeys(routes):
        reply = page.request.get(f"{base}/api/v1/views/{route.lstrip('/')}")
        if reply.ok and {"card", "list"} <= set(reply.json()["view_mode"]):
            found.append(route)
    return found


def test_every_action_with_cards_and_list_offers_both_buttons(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    routes = card_and_list_routes(page, live_server)
    assert len(routes) >= 8, routes
    list_button = page.get_by_role("button", name="List", exact=True)
    cards_button = page.get_by_role("button", name="Cards", exact=True)
    for route in routes:
        page.goto(f"{live_server.url}{route}")
        settled(page)
        if page.url.removeprefix(live_server.url) != route:
            continue  # the route has no screen of its own (it redirects); the report says so
        expect(list_button, route).to_have_count(1)
        expect(cards_button, route).to_have_count(1)
    page.goto(f"{live_server.url}/discovery")
    settled(page)
    expect(cards_button).to_have_count(0)
