"""The last repairs of the page top: a record field inside a panel and under a resting mouse,
saving while it looks a name up, and the title row of a list."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Client, Project
from base.tests.outbox_helpers import committed

from .test_pagetop_e2e import LETTERS, box, middle, open_page
from .test_pagetop_repairs_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: PLC0414
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]


@pytest.mark.parametrize("how", ["click", "window-by-mouse", "window-by-keyboard"])
def test_a_record_of_a_custom_filter_is_picked_and_the_panel_stands(
    page, live_server, ui_world, how
):
    open_page(page, live_server, ui_world, "/environments?view=list")
    page.get_by_role("button", name="Search options", exact=True).click()
    panel = page.get_by_role("dialog", name="Search options", exact=True)
    panel.get_by_role("button", name="Add custom filter", exact=True).click()
    choose(page, "Field", "Client")
    field = panel.get_by_role("combobox", name="Value", exact=True)
    window = page.get_by_role("dialog", name="Search: Client")
    if how == "click":
        field.click()
        page.get_by_role("option", name="Acme Trading").click()
    elif how == "window-by-mouse":
        field.click()
        page.get_by_role("option", name="Search more…").click()
        window.get_by_role("link", name="Acme Trading").click()
    else:
        field.press_sequentially("Acm")
        expect(page.get_by_role("option", name="Acme Trading")).to_have_attribute(
            "data-focused", "true"
        )
        field.press("ArrowDown")
        field.press("Enter")
        row = window.get_by_role("link", name="Acme Trading")
        expect(row).to_be_visible()
        row.focus()
        page.keyboard.press("Enter")
    expect(window).to_have_count(0)
    expect(field).to_have_value("Acme Trading")
    if how != "click":
        expect(field).to_be_focused()
    expect(panel).to_be_visible()
    panel.get_by_role("button", name="Apply filter", exact=True).click()
    page.wait_for_url("**domain=*")


def test_escape_in_the_window_returns_to_the_field(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects/new")
    field = page.get_by_role("combobox", name="Client", exact=True)
    field.click()
    page.get_by_role("option", name="Search more…").click()
    window = page.get_by_role("dialog", name="Search: Client")
    expect(window.locator("tbody tr").first).to_be_visible()
    page.keyboard.press("Escape")
    expect(window).to_have_count(0)
    expect(field).to_be_focused()


def test_a_resting_mouse_marks_nothing(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects/new")
    field = page.get_by_role("combobox", name="Client", exact=True)
    more = page.get_by_role("option", name="Search more…")
    field.press_sequentially("Acm")
    expect(page.get_by_role("option", name="Acme Trading")).to_be_visible()
    spot = box(more)
    field.fill("")
    page.keyboard.press("Escape")
    expect(more).to_have_count(0)
    # the mouse rests where the list will open
    page.mouse.move(spot["x"] + 20, spot["y"] + spot["height"] / 2)
    field.press_sequentially("Acm")
    expect(page.get_by_role("option", name="Acme Trading")).to_have_attribute(
        "data-focused", "true"
    )
    page.wait_for_timeout(500)
    expect(more).not_to_have_attribute("data-focused", "true")
    field.press("Tab")
    expect(field).to_have_value("Acme Trading")
    expect(page.get_by_role("dialog")).to_have_count(0)
    # a moved mouse marks the row it is on
    field.click()
    page.mouse.move(spot["x"] + 25, spot["y"] + spot["height"] / 2)
    more.hover()
    expect(more).to_have_attribute("data-focused", "true")


def test_save_before_the_choices_arrive_takes_the_name_shown(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects/new")
    page.get_by_role("textbox", name="Name", exact=True).fill("Saved at once")
    held: list[Any] = []
    page.route("**/tenancy.client/?*search=Acme*", lambda route: held.append(route))
    page.get_by_role("combobox", name="Client", exact=True).fill("Acme Trading")
    page.get_by_role("button", name="Save changes", include_hidden=True).click()
    page.wait_for_timeout(500)
    assert held
    for route in held:
        route.continue_()
    page.wait_for_url("**/projects/*?*")
    assert Project.objects.get(name="Saved at once").client.name == "Acme Trading"


# The ring of the focused link ends above the name; the name's letters start below that.
RING = """a => { const s = a.querySelector('span'), c = getComputedStyle(s);
  return s.getBoundingClientRect().bottom + parseFloat(c.outlineOffset)
    + parseFloat(c.outlineWidth) }"""


@pytest.mark.parametrize("width", [1440, 375])
def test_the_ring_of_the_parent_link_does_not_cross_the_name(page, live_server, ui_world, width):
    open_page(page, live_server, ui_world, f"/environments/{ui_world['prod'].pk}", width)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    link = crumbs.get_by_role("link")
    page.keyboard.press("Tab")
    link.focus()
    assert link.evaluate(RING) <= box(crumbs.locator("[aria-current=page]"))["y"] + 0.5
    assert link.evaluate(LETTERS)["height"] > 0


@pytest.mark.parametrize("width", [1280, 1440])
def test_the_gear_follows_the_title_under_a_long_parent(page, live_server, ui_world, width):
    client = Client.objects.create(
        name="Al Noor International Trading and Hospitality Holding", slug="al-noor"
    )
    Project.objects.create(name="Al Noor website", client=client)
    open_page(page, live_server, ui_world, f"/clients/{client.pk}", width)
    page.get_by_role("link", name="1 Project", exact=True).click()
    page.wait_for_url("**/projects?*")
    settled(page)
    # where the title's letters end: its box may be as wide as the parent above it
    end = page.locator("main h1").evaluate(
        "e => { const r = document.createRange(); r.selectNodeContents(e);"
        " return r.getBoundingClientRect().right }"
    )
    gear = box(page.get_by_role("button", name="List actions"))
    assert 0 <= gear["x"] - end <= 12, (end, gear)


def test_the_arrow_of_a_sorted_column_is_level_with_its_word(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/clients?view=list")
    heads = page.locator("thead th [class*=columnTitle]")
    word = """e => { const r = document.createRange(); r.selectNodeContents(e.firstChild);
      const b = r.getBoundingClientRect(); return [b.y, b.y + b.height / 2] }"""
    before = heads.first.evaluate(word)
    heads.first.click()
    arrow = heads.first.locator("svg")
    expect(arrow).to_be_visible()
    settled(page)
    after = heads.first.evaluate(word)
    assert abs(after[0] - before[0]) < 0.5, (before, after)
    assert abs(middle(box(arrow)) - after[1]) <= 1, (box(arrow), after)


def test_settings_keep_the_search_in_the_title_row(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/access")
    title = box(page.locator("main h1"))
    search = box(page.get_by_label("Search this list", exact=True))
    assert search["y"] < title["bottom"] and search["bottom"] > title["y"], (title, search)


def test_the_phones_header_keeps_one_row_with_the_bell(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/environments?view=list", 375)
    header = page.locator("header")
    account = box(header.get_by_role("button", name="Account menu"))
    bell = box(header.get_by_role("button", name="Inbox"))
    assert abs(middle(account) - middle(bell)) < 2, (account, bell)
