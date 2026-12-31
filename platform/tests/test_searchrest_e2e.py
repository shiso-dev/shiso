"""The search box in the browser (packet searchrest): the keyboard on a tag's cross, a favourite
as one tag, a quick double Backspace, and a box of several tags."""

import pytest
from playwright.sync_api import Page, expect

from base.tests.outbox_helpers import committed

from .test_lists1_e2e import TERMS, chip, patient, search_by, start
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
__all__ = ["patient"]

FIVE = f"{TERMS}&filter=production,staging&group_by=client"


@pytest.mark.parametrize("key", ["Enter", " "])
def test_a_tag_removed_by_the_keyboard_passes_the_focus_on(page: Page, live_server, ui_world, key):
    # one tag each: all fields, the name, the client
    fields = "search_field=%2Cname%2Cclient__name"
    start(page, live_server, ui_world, f"environments?search=a%0Ab%0Ac&{fields}")
    chip(page, "Name: b").press(key)
    expect(chip(page, "Client: c")).to_be_focused()
    page.keyboard.press(key)
    expect(chip(page, "All fields: a")).to_be_focused()
    page.keyboard.press(key)
    expect(page.locator("#list-search")).to_be_focused()
    page.wait_for_timeout(500)
    expect(page.locator("#list-search")).to_be_focused()


def test_an_applied_favourite_is_one_tag(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments")
    search_by(page, box, "client", "beta")
    search_by(page, box, "name", "production")
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Save current search").click()
    page.get_by_label("Favourite name").fill("Beta production")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("button", name="Beta production", exact=True)).to_be_visible()
    page.goto(live_server.url + "/environments")
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Beta production", exact=True).click()
    star = page.get_by_role("button", name="Remove Beta production")
    expect(star).to_be_visible()
    expect(page.locator("[data-search-box] [data-cross]")).to_have_count(1)
    search_by(page, box, "name", "zzz")
    expect(chip(page, "Name: zzz")).to_be_visible()
    expect(page.locator("[data-search-box] [data-cross]")).to_have_count(2)
    page.reload()
    expect(star).to_be_visible()
    star.click()
    expect(star).to_have_count(0)
    expect(chip(page, "Name: zzz")).to_be_visible()
    expect(page.locator("[data-search-box] [data-cross]")).to_have_count(1)


def test_a_double_backspace_removes_two_tags(page: Page, live_server, ui_world):
    start(page, live_server, ui_world, f"environments?{TERMS}&filter=production")
    box = page.locator("#list-search")
    box.focus()
    box.press("Backspace")
    box.press("Backspace")
    expect(page.locator("[data-search-box] [data-cross]")).to_have_count(1)
    expect(chip(page, "Client: acme")).to_be_visible()


# the tags' lines, the room beside the last tag and whether the field stands alone
LINES = """() => {
  const box = document.querySelector('[data-search-box]'), field = box.querySelector('input')
  const tags = [...box.querySelectorAll('span:has(> button)')].map(e => e.getBoundingClientRect())
  const f = field.getBoundingClientRect(), last = tags.at(-1)
  const end = box.getBoundingClientRect().right - parseFloat(getComputedStyle(box).paddingRight)
  return {lines: new Set(tags.map(t => Math.round(t.top))).size,
    alone: f.top + f.height / 2 - (last.top + last.height / 2) > 1, room: end - last.right,
    height: box.getBoundingClientRect().height}
}"""


@pytest.mark.parametrize("width", [1100, 375])
def test_a_box_of_several_tags_uses_the_width(page: Page, live_server, ui_world, width):
    page.set_viewport_size({"width": width, "height": 900})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    for address in (TERMS, FIVE):
        page.goto(f"{live_server.url}/environments?{address}")
        expect(page.get_by_role("combobox", name="Search this list")).to_be_visible(timeout=45000)
        expect(page.locator("[data-search-box] [data-cross]").first).to_be_visible()
        at = page.evaluate(LINES)
        if width == 1100:
            assert not at["alone"] or at["room"] < 72, at
        else:
            # three lines of tags and the field's own, the rest scrolls inside
            assert at["height"] <= 4 * 44 + 8, at


def test_an_unknown_search_field_is_left_out_and_said(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    # at once, not after the rows: a notice goes away by itself
    page.goto(f"{live_server.url}/environments?search=x&search_field=client")
    expect(page.get_by_text("This list cannot be searched by").first).to_be_visible()
    expect(page.locator("main table")).to_be_visible(timeout=45000)
    expect(page.get_by_text("This did not load")).to_have_count(0)
