"""U5r3c2 in the built browser app: Back (the phone back gesture, and the browser button at every
width) closes the top dialog, sheet or menu instead of leaving the page (feature 12)."""

import re

import pytest
from playwright.sync_api import Page, expect

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
SEARCH = "Search projects, servers and everything else"
WIDTHS = pytest.mark.parametrize("width", [375, 1280])


def start(page: Page, live_server, ui_world, width: int, path: str):
    """The previous page first, so a Back that leaves the page has somewhere to land."""
    page.set_viewport_size({"width": width, "height": 900})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/attention")
    settled(page)
    page.goto(f"{live_server.url}{path}")
    settled(page)
    return page.url


def back_and_settle(page: Page):
    page.go_back()
    page.wait_for_timeout(250)


def traffic(page: Page) -> list[str]:
    """Data, script and document requests the page makes from now on."""
    seen: list[str] = []
    page.on(
        "request",
        lambda request: (
            seen.append(request.url)
            if request.resource_type in ("fetch", "xhr", "script", "document")
            else None
        ),
    )
    return seen


def add_server(page: Page):
    page.get_by_role("button", name="Add server", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add server")
    expect(dialog).to_be_visible()
    page.wait_for_timeout(250)  # the layer engine loads with the first layer
    return dialog


@WIDTHS
def test_back_closes_a_dialog_then_leaves_the_page(page, live_server, ui_world, width):
    url = start(page, live_server, ui_world, width, "/hosts?view=card")
    dialog = add_server(page)
    seen = traffic(page)
    back_and_settle(page)
    expect(dialog).to_have_count(0)
    assert page.url == url
    assert seen == []  # no data, view or script request: the router never saw it
    back_and_settle(page)
    expect(page).to_have_url(re.compile(r"/attention$"))


@WIDTHS
def test_escape_removes_the_entry_so_the_next_back_leaves(page, live_server, ui_world, width):
    url = start(page, live_server, ui_world, width, "/hosts?view=card")
    length = page.evaluate("history.length")
    for _ in range(3):
        dialog = add_server(page)
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        page.wait_for_timeout(250)
    assert page.evaluate("history.length") <= length + 1  # no growth per open
    assert page.url == url
    back_and_settle(page)
    expect(page).to_have_url(re.compile(r"/attention$"))


@WIDTHS
def test_a_menu_closes_on_back(page, live_server, ui_world, width):
    url = start(page, live_server, ui_world, width, "/attention")
    page.get_by_role("button", name="Account menu").click()
    menu = page.get_by_role("menu", name="Account menu")
    expect(menu).to_be_visible()
    page.wait_for_timeout(250)
    back_and_settle(page)
    expect(menu).to_have_count(0)
    assert page.url == url


@WIDTHS
def test_a_submenu_over_a_menu_takes_two_backs(page, live_server, ui_world, width):
    url = start(page, live_server, ui_world, width, "/design/components")
    page.get_by_role("button", name="Open menu").click()
    page.get_by_role("menuitem", name="More options").click()
    sub = page.get_by_role("menuitem", name="Sub item one")
    expect(sub).to_be_visible()
    page.wait_for_timeout(250)
    back_and_settle(page)
    expect(sub).to_have_count(0)
    expect(page.get_by_role("menuitem", name="First item")).to_be_visible()
    back_and_settle(page)
    expect(page.get_by_role("menuitem", name="First item")).to_have_count(0)
    assert page.url == url


@WIDTHS
def test_a_command_that_navigates_is_not_undone_by_its_layer(page, live_server, ui_world, width):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/attention")
    settled(page)
    page.keyboard.press("Control+k")
    box = page.get_by_role("combobox", name=SEARCH)
    expect(box).to_be_focused()
    expect(page.get_by_role("listbox", name="Search results")).to_be_visible()
    page.wait_for_timeout(250)
    box.fill("projec")
    page.get_by_role("option", name=re.compile(r"^Projects")).first.click()
    expect(page).to_have_url(re.compile(r"/projects$"))
    settled(page)
    page.wait_for_timeout(400)
    assert re.search(r"/projects$", page.url)  # the layer closing did not go back
    expect(page.get_by_role("listbox", name="Search results")).to_have_count(0)
    back_and_settle(page)
    expect(page).to_have_url(re.compile(r"/attention$"))
    expect(page.get_by_role("listbox", name="Search results")).to_have_count(0)


@WIDTHS
def test_a_dirty_dialog_asks_on_back_and_stays_until_left(page, live_server, ui_world, width):
    url = start(page, live_server, ui_world, width, "/hosts?view=card")
    dialog = add_server(page)
    dialog.get_by_role("textbox", name="Name", exact=True).fill("half-typed")
    asked: list[str] = []

    def answer(stay: bool):
        def handle(prompt):
            asked.append(prompt.message)
            prompt.dismiss() if stay else prompt.accept()

        page.once("dialog", handle)

    answer(stay=True)
    back_and_settle(page)
    assert len(asked) == 1
    expect(dialog).to_be_visible()
    answer(stay=True)
    back_and_settle(page)  # its entry is back, so a second Back asks again
    assert len(asked) == 2
    expect(dialog).to_be_visible()
    answer(stay=False)
    back_and_settle(page)
    assert len(asked) == 3
    expect(dialog).to_have_count(0)
    assert page.url == url
    back_and_settle(page)
    expect(page).to_have_url(re.compile(r"/attention$"))


@WIDTHS
def test_a_menu_item_that_navigates_is_not_undone_by_its_layer(page, live_server, ui_world, width):
    start(page, live_server, ui_world, width, "/attention")
    page.get_by_role("button", name="Account menu").click()
    expect(page.get_by_role("menu", name="Account menu")).to_be_visible()
    page.wait_for_timeout(250)
    page.get_by_role("menuitem", name="Preferences").click()
    expect(page).to_have_url(re.compile(r"/preferences$"))
    page.wait_for_timeout(400)
    assert re.search(r"/preferences$", page.url)
    expect(page.get_by_role("menu")).to_have_count(0)
    back_and_settle(page)
    expect(page).to_have_url(re.compile(r"/attention$"))
    expect(page.get_by_role("menu")).to_have_count(0)


@WIDTHS
def test_a_layer_entry_left_by_a_reload_never_costs_the_page_before(
    page, live_server, ui_world, width
):
    url = start(page, live_server, ui_world, width, "/hosts?view=card")
    add_server(page)
    page.reload()
    settled(page)
    dialog = add_server(page)  # loads the layer engine again
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    page.wait_for_timeout(250)
    back_and_settle(page)  # onto the page's own entry: the page stays
    assert page.url == url
    back_and_settle(page)
    expect(page).to_have_url(re.compile(r"/attention$"))
