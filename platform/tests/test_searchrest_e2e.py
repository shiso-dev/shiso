"""The search box in the browser (packet searchrest): the keyboard on a tag's cross, a favourite
as one tag, a quick double Backspace, and a box of several tags."""

from urllib.parse import urlencode

import pytest
from playwright.sync_api import Page, expect

from base.tests.outbox_helpers import committed

from .test_lists1_e2e import TERMS, chip, patient, query, search_by, start
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
__all__ = ["patient"]

FIVE = f"{TERMS}&filter=production,not_checked&group_by=client"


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
    # S6: the field has the keyboard
    expect(page.get_by_label("Favourite name")).to_be_focused()
    page.keyboard.type("Beta production")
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


# one field each, long enough that two tags pass the middle third of the row
WORDS = (
    ("", "firstwordoftags"),
    ("name", "secondwordoftags"),
    ("client__name", "thirdwordoftags"),
    ("name~1", "fourthword"),
    ("client__name~1", "fifthword"),
)
# the box, where the list begins, and whether the field stands alone while the box could be wider
# (the pager keeps 288px, or half the row where that is less)
BOX = """() => {
  const box = document.querySelector('[data-search-box]'), field = box.querySelector('input')
  const bar = getComputedStyle(box.parentElement), b = box.getBoundingClientRect()
  const gap = parseFloat(bar.columnGap), half = (box.parentElement.clientWidth - gap) / 2
  const most = box.parentElement.clientWidth - gap - Math.min(288, half)
  const tags = [...box.querySelectorAll('span:has(> button)')].map(e => e.getBoundingClientRect())
  const f = field.getBoundingClientRect(), last = tags.at(-1)
  return {left: b.left, width: b.width, height: b.height,
    top: document.querySelector('main p[data-match], main table').getBoundingClientRect().top,
    lines: new Set(tags.map(t => Math.round(t.top))).size,
    alone: !!last && f.top + f.height / 2 - (last.top + last.height / 2) > 1,
    narrow: b.width < most - 1}
}"""


@pytest.mark.parametrize("width", [1280, 1440])
def test_the_box_grows_wider_before_downwards(page: Page, live_server, ui_world, width):
    """Rule 6."""
    page.set_viewport_size({"width": width, "height": 900})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    seen = []
    for count in (0, 1, 2, 5):
        pairs = WORDS[:count]
        fields = ",".join(field for field, _ in pairs)
        words = "\n".join(word for _, word in pairs)
        asked = urlencode({"search": words, "search_field": fields})
        page.goto(f"{live_server.url}/environments?{asked}")
        expect(page.locator("main table")).to_be_visible(timeout=45000)
        expect(page.locator("[data-search-box] [data-cross]")).to_have_count(count)
        expect(page.get_by_role("button", name="Search options")).to_be_visible()
        page.wait_for_timeout(300)
        seen.append(at := page.evaluate(BOX))
        assert not (at["alone"] and at["narrow"]), (count, at)
        assert at["lines"] <= 1 or not at["narrow"], (count, at)
    assert len({at["left"] for at in seen}) == 1, seen
    assert seen[1]["height"] == seen[0]["height"], seen
    assert seen[2]["width"] > seen[0]["width"] + 20, seen


@pytest.mark.parametrize("more", ["", "&group_by=client"])
def test_nothing_found_offers_to_clear_the_search(page: Page, live_server, ui_world, more):
    """Rule 7 (S2)."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/environments?filter=production&search=zzzz{more}")
    expect(page.get_by_text("Nothing matches this search.")).to_be_visible(timeout=45000)
    clear = page.get_by_role("button", name="Clear search")
    at = clear.bounding_box()
    page.wait_for_timeout(700)
    assert clear.bounding_box() == at
    # the keyboard reaches it from the box
    box = page.locator("#list-search")
    box.focus()
    for _ in range(15):
        page.keyboard.press("Tab")
        if clear.evaluate("button => button === document.activeElement"):
            break
    expect(clear).to_be_focused()
    page.keyboard.press("Enter")
    expect(clear).to_have_count(0)
    expect(box).to_be_focused()
    expect(chip(page, "Production")).to_be_visible()
    assert "search" not in query(page), page.url


def test_attention_offers_to_clear_the_search(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/attention?search=zzzz")
    expect(page.get_by_text("Nothing matches this search.")).to_be_visible(timeout=45000)
    page.get_by_role("button", name="Clear search").click()
    expect(page.locator("#list-search")).to_be_focused()
    assert "search" not in query(page), page.url


def test_filters_alone_keep_their_sentence(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    domain = urlencode({"domain": '[["name","=","zzzz"]]'})
    page.goto(f"{live_server.url}/environments?{domain}")
    expect(page.get_by_text("match these filters.")).to_be_visible(timeout=45000)
    expect(page.get_by_role("button", name="Clear search")).to_have_count(0)


def test_tab_leaves_an_empty_list_that_only_filters_emptied(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    domain = urlencode({"domain": '[["name","=","zzzz"]]'})
    page.goto(f"{live_server.url}/environments?{domain}")
    expect(page.get_by_text("match these filters.")).to_be_visible(timeout=45000)
    page.locator("#list-search").focus()
    inside = []
    for _ in range(25):
        page.keyboard.press("Tab")
        inside.append(page.evaluate("!!document.activeElement.closest('[role=grid]')"))
    assert True in inside and False in inside[inside.index(True) :], inside
