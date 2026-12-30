"""A help window holds its whole text: inside its box, on the screen, to the last line."""

import base64
from typing import Any

import pytest
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: F401
from .ui_gates import HELP_BOX_JS
from .walk_inventory import inventory

pytestmark = [pytest.mark.e2e, committed]

SLOW = 20_000  # a busy PC
SIZES = [(1440, 900), (1280, 720), (375, 700)]
ICONS = "button[aria-label^='Help:']:visible"
# the icon is put where the screen's top, middle and bottom are; the window follows it
PLACE = """(e, at) => {
  const x = e.getBoundingClientRect().left;
  e.popover = 'manual';  // the top layer: nothing of the page lies over it
  e.showPopover();
  const y = {top: 4, middle: (innerHeight - e.offsetHeight) / 2,
             bottom: innerHeight - e.offsetHeight - 4}[at];
  Object.assign(e.style, {position: 'fixed', inset: 'auto', margin: 0,
                          left: x + 'px', top: y + 'px'});
}"""
BACK = "e => { e.removeAttribute('style'); e.removeAttribute('popover'); }"
LINES = "e => e.scrollHeight - e.clientHeight"


def status_list(page: Any, live_server: Any, size: tuple[int, int]) -> Any:
    ensure_roles()
    authenticate(page, live_server, make_admin("help-admin"))
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.goto(f"{live_server.url}/environments")
    icon = page.locator("button[aria-label='Help: Status']:visible").first
    expect(icon).to_be_visible(timeout=SLOW)
    settled(page)  # a list that still loads draws its head again, which closes a window
    return icon


def open_at(page: Any, icon: Any, at: str) -> Any:
    icon.evaluate(PLACE, at)
    icon.click()
    tip = page.get_by_role("tooltip")
    expect(tip).to_be_visible()
    return tip


def close(page: Any, icon: Any) -> None:
    page.keyboard.press("Escape")
    expect(page.get_by_role("tooltip")).to_have_count(0)
    page.evaluate("document.activeElement.blur()")
    icon.evaluate(BACK)


def test_status_of_the_environments_holds_its_text(page, live_server, world):  # noqa: F811
    icon = status_list(page, live_server, (1280, 720))
    faults = []
    for at in ("top", "middle", "bottom"):
        tip = open_at(page, icon, at)
        faults += [f"{at}: {line}" for line in tip.evaluate(HELP_BOX_JS)]
        if at == "middle":
            if tip.evaluate(LINES) > 0:
                faults.append(f"middle: {tip.evaluate(LINES)} px do not fit without scrolling")
            words = tip.locator("li strong").all_inner_texts()
            assert "Last check: offline:" in words and "Not monitored:" in words, words
        close(page, icon)
    assert faults == []


def scrolled(tip: Any) -> float:
    return float(tip.evaluate("e => e.scrollTop"))


def test_a_long_help_scrolls_by_wheel_and_keys_and_stays_open(page, live_server, world):  # noqa: F811
    icon = status_list(page, live_server, (1280, 260))
    page.mouse.move(5, 5, steps=3)  # react-aria opens on hover once a pointer has moved
    icon.hover()
    tip = page.get_by_role("tooltip")
    expect(tip).to_be_visible()
    assert tip.evaluate(LINES) > 0, "nothing to scroll at this height"
    box = tip.bounding_box()
    # the pointer walks from the icon into the window, over the gap between them
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=12)
    page.wait_for_timeout(600)
    expect(tip).to_be_visible()
    page.mouse.wheel(0, 2000)
    page.wait_for_timeout(300)
    assert scrolled(tip) > 0
    page.mouse.wheel(0, 2000)  # at the end the page does not move and close it
    page.wait_for_timeout(300)
    expect(tip).to_be_visible()
    page.mouse.click(box["x"] + 4, box["y"] + 4)  # a click inside leaves it open
    page.wait_for_timeout(300)
    expect(tip).to_be_visible()
    page.mouse.move(5, 5, steps=5)
    expect(tip).to_have_count(0)

    icon.click()  # the icon has the focus
    expect(tip).to_be_visible()
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)
    down = scrolled(tip)
    assert down > 0
    page.keyboard.press("ArrowUp")
    page.wait_for_timeout(300)
    assert scrolled(tip) < down
    page.keyboard.press("Escape")
    expect(tip).to_have_count(0)


def test_on_a_touch_screen_a_long_help_scrolls_by_a_finger(page, live_server, world):  # noqa: F811
    ensure_roles()
    context = page.context.browser.new_context(
        viewport={"width": 1280, "height": 260}, has_touch=True, is_mobile=True
    )
    phone = context.new_page()
    authenticate(phone, live_server, make_admin("touch-help"))
    phone.goto(f"{live_server.url}/environments")
    icon = phone.locator("button[aria-label='Help: Status']:visible").first
    expect(icon).to_be_visible(timeout=SLOW)
    settled(phone)
    icon.tap()
    tip = phone.get_by_role("tooltip")
    expect(tip).to_be_visible()
    assert tip.evaluate(HELP_BOX_JS) == []
    tip.evaluate("e => e.scrollTop = 0")
    assert tip.evaluate(LINES) > 0, "nothing to scroll at this height"
    box = tip.bounding_box()
    cdp = context.new_cdp_session(phone)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] - 10

    def touch(kind: str, *at: float) -> None:
        points = [{"x": x, "y": at[0]}] if at else []
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    touch("touchStart", y)
    for step in range(1, 9):
        touch("touchMove", y - 12 * step)
        phone.wait_for_timeout(30)
    touch("touchEnd")
    phone.wait_for_timeout(500)
    expect(tip).to_be_visible()
    assert scrolled(tip) > 0
    tip.tap()  # a tap inside leaves it open
    phone.wait_for_timeout(300)
    expect(tip).to_be_visible()
    icon.tap()  # a second tap closes it
    expect(tip).to_have_count(0)
    context.close()


@pytest.mark.parametrize("part", [0, 1])
def test_the_longest_help_of_every_list_and_form(page, live_server, ui_world, part):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    surfaces = [s for s in inventory(page, live_server) if s.mode in ("view", "create", "edit")]
    faults: list[str] = []
    skipped: list[str] = []
    seen: dict[str, str] = {}  # the help's words: where first met
    for surface in surfaces[part::2]:
        page.set_viewport_size({"width": 1440, "height": 900})
        route = surface.route.format(env=ui_world["envs"][0].pk)
        page.goto(live_server.url + route)
        try:
            settled(page)
        except AssertionError:
            if "Page not found" not in page.locator("main h1").all_text_contents():
                raise
            skipped.append(route)  # this record has no such mode: there is no page to read
            continue
        longest, words = "", ""
        for icon in page.locator(ICONS).all():
            tip = open_at(page, icon, "middle")
            text = tip.inner_text()
            if len(text) > len(words):
                longest, words = icon.get_attribute("aria-label"), text
            close(page, icon)
        if not longest or words in seen:
            continue
        seen[words] = surface.name
        for width, height in SIZES:
            page.set_viewport_size({"width": width, "height": height})
            icon = page.locator(f"button[aria-label='{longest}']:visible")
            if not icon.count():
                continue  # this width shows no such label
            for at in ("top", "middle", "bottom"):
                tip = open_at(page, icon.first, at)
                faults += [
                    f"{surface.name} {longest} {width}x{height} {at}: {line}"
                    for line in tip.evaluate(HELP_BOX_JS)
                ]
                close(page, icon.first)
    print("helps", part, sorted(seen.values()), "no page:", skipped)
    assert seen, "no help was met"
    assert faults == [], "\n".join(faults)


# the colour of the window 3px inside its top and bottom edges against its middle, beside the text
EDGES = """async (b64) => {
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const image = await createImageBitmap(new Blob([bytes], {type: 'image/png'}));
  const ctx = new OffscreenCanvas(image.width, image.height).getContext('2d');
  ctx.drawImage(image, 0, 0);
  const at = y => [...ctx.getImageData(9, y, 1, 1).data].slice(0, 3);
  const middle = at(Math.floor(image.height / 2));
  const off = y => at(y).reduce((sum, v, i) => sum + Math.abs(v - middle[i]), 0) > 6;
  return {top: off(2), bottom: off(image.height - 3)};
}"""


def edges(page: Any, tip: Any) -> dict[str, bool]:
    page.wait_for_timeout(300)  # the scroll is painted
    return dict(page.evaluate(EDGES, base64.b64encode(tip.screenshot()).decode()))


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_edge_with_more_text_behind_it_says_so(page, live_server, world, scheme):  # noqa: F811
    ensure_roles()
    context = page.context.browser.new_context(
        viewport={"width": 375, "height": 500},
        has_touch=True,
        is_mobile=True,
        color_scheme=scheme,
    )
    phone = context.new_page()
    authenticate(phone, live_server, make_admin("edge-help"))
    phone.goto(f"{live_server.url}/environments")
    icon = phone.locator("button[aria-label='Help: Status']:visible").first
    expect(icon).to_be_visible(timeout=SLOW)
    settled(phone)
    icon.evaluate(PLACE, "middle")
    icon.tap()
    tip = phone.get_by_role("tooltip")
    expect(tip).to_be_visible()
    assert tip.evaluate(LINES) > 0, "nothing to scroll at this height"
    assert phone.evaluate("document.documentElement.dataset.theme") == scheme
    assert edges(phone, tip) == {"top": False, "bottom": True}
    tip.evaluate("e => e.scrollTop = 10")
    assert edges(phone, tip) == {"top": True, "bottom": True}
    tip.evaluate("e => e.scrollTop = e.scrollHeight")
    assert edges(phone, tip) == {"top": True, "bottom": False}
    context.close()


def test_a_short_help_has_no_shade_at_its_edges(page, live_server, world):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("short-help"))
    page.goto(f"{live_server.url}/mail-servers/new")
    icon = page.locator("button[aria-label='Help: Host']:visible").first
    expect(icon).to_be_visible(timeout=SLOW)
    settled(page)
    icon.click()
    tip = page.get_by_role("tooltip")
    expect(tip).to_be_visible()
    assert edges(page, tip) == {"top": False, "bottom": False}


def hover(page: Any, icon: Any) -> Any:
    box = icon.bounding_box()
    page.mouse.move(5, 700)
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=6)
    tip = page.get_by_role("tooltip")
    expect(tip).to_be_visible()
    return tip


def test_escape_closes_the_help_of_a_fresh_list_every_time(page, live_server, world):  # noqa: F811
    status_list(page, live_server, (1280, 720))
    open_after = []
    for attempt in range(20):
        page.goto(f"{live_server.url}/environments?view=list")
        icon = page.locator("button[aria-label='Help: Status']:visible").first
        expect(icon).to_be_visible(timeout=SLOW)
        settled(page)
        tip = hover(page, icon)
        page.keyboard.press("Escape")
        page.wait_for_timeout(700)  # longer than the delays to open and to close
        if tip.count():
            open_after.append(attempt)
    assert open_after == []
    box = icon.bounding_box()
    page.mouse.move(box["x"] + 3, box["y"] + 3, steps=3)  # still on the icon
    page.wait_for_timeout(700)
    expect(tip).to_have_count(0)
    hover(page, icon)  # it left and came back


# the badges of the column "Status" that the help window lies over, and how many it was held against
COVERED = """tip => {
  const heads = [...document.querySelectorAll('[role=columnheader]')];
  const at = heads.findIndex(h => h.textContent.trim().startsWith('Status'));
  const box = tip.getBoundingClientRect(), covered = [];
  let met = 0;
  for (const row of document.querySelectorAll('tbody tr')) {
    const range = document.createRange();
    range.selectNodeContents(row.children[at]);
    const r = range.getBoundingClientRect();
    met += 1;
    if (r.left < box.right && r.right > box.left && r.top < box.bottom && r.bottom > box.top)
      covered.push(row.children[at].textContent.trim());
  }
  return {met, covered};
}"""


@pytest.mark.parametrize("size", [(1440, 900), (1280, 720)])
def test_the_help_of_the_list_leaves_its_badges_visible(page, live_server, world, size):  # noqa: F811
    icon = status_list(page, live_server, size)
    found = hover(page, icon).evaluate(COVERED)
    assert found["met"] > 0 and found["covered"] == [], found


def test_a_hand_reaches_the_window_beside_the_column(page, live_server, world):  # noqa: F811
    icon = status_list(page, live_server, (1440, 900))
    tip = hover(page, icon)
    start, box = icon.bounding_box(), tip.bounding_box()
    x, y = start["x"] + start["width"] / 2, start["y"] + start["height"] / 2
    for step in range(1, 9):  # some 300 ms, longer than the delay of a help above its icon
        down = y + (box["y"] + 20 - y) * step / 8  # the window begins under the heads
        page.mouse.move(x + (box["x"] + 20 - x) * step / 8, down)
        page.wait_for_timeout(40)
    page.wait_for_timeout(600)
    expect(tip).to_be_visible()


def test_one_space_follows_the_bold_word(page, live_server, world):  # noqa: F811
    icon = status_list(page, live_server, (1280, 720))
    strong = hover(page, icon).locator("li strong").first
    assert strong.evaluate("e => getComputedStyle(e).marginInlineEnd") == "0px"


def test_the_help_by_keys_from_the_table(page, live_server, world):  # noqa: F811
    status_list(page, live_server, (1280, 260))
    focused = "() => document.activeElement.getAttribute('role')"
    for _ in range(60):
        page.keyboard.press("Tab")
        if page.evaluate(focused) == "row":
            break
    assert page.evaluate(focused) == "row"
    page.keyboard.press("ArrowUp")
    icon = page.locator("button[aria-label='Help: Status']:visible").first
    for _ in range(20):
        if icon.evaluate("e => e === document.activeElement"):
            break
        page.keyboard.press("ArrowRight")
    expect(icon).to_be_focused()
    tip = page.get_by_role("tooltip")
    expect(tip).to_be_visible()
    assert tip.get_attribute("id") in (icon.get_attribute("aria-describedby") or "")
    assert tip.evaluate(LINES) > 0, "nothing to scroll at this height"
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)
    assert scrolled(tip) > 0
    page.keyboard.press("Escape")
    expect(tip).to_have_count(0)
    expect(icon).to_be_focused()


def head_of(icon: Any) -> Any:
    return icon.locator("xpath=ancestor::*[@role='columnheader']").bounding_box()


@pytest.mark.parametrize("size", [(1279, 720), (1440, 900), (1800, 900)])
def test_the_help_begins_under_the_row_of_heads(page, live_server, world, size):  # noqa: F811
    icon = status_list(page, live_server, size)
    tip = hover(page, icon)
    head, box = head_of(icon), tip.bounding_box()
    assert box["y"] == pytest.approx(head["y"] + head["height"], abs=1)
    assert box["x"] >= head["x"] + head["width"]
    other = page.locator("button[aria-label='Help: Incidents']:visible").first
    there = other.bounding_box()
    page.mouse.move(there["x"] + 3, there["y"] + 3, steps=8)
    expect(tip).to_contain_text("How many are open")
    expect(tip).to_have_count(1)


# the names of the first column that the help window lies over
NAMES_COVERED = """tip => {
  const box = tip.getBoundingClientRect(), covered = [];
  const rows = [...document.querySelectorAll('tbody tr')];
  for (const row of rows) {
    const range = document.createRange();
    range.selectNodeContents(row.children[0]);
    const r = range.getBoundingClientRect();
    if (r.left < box.right && r.right > box.left && r.top < box.bottom && r.bottom > box.top)
      covered.push(row.children[0].textContent.trim());
  }
  return {met: rows.length, covered};
}"""


def project_page(page: Any, live_server: Any, world: Any, width: int, label: str) -> Any:
    ensure_roles()
    authenticate(page, live_server, make_admin("project-help"))
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{live_server.url}/projects/{world.a1.pk}")
    icon = page.locator(f"button[aria-label='Help: {label}']:visible").first
    expect(icon).to_be_visible(timeout=SLOW)
    settled(page)
    return icon


@pytest.mark.parametrize("width", [1024, 1100, 1440])
def test_the_help_of_a_project_leaves_the_names_visible(page, live_server, world, width):  # noqa: F811
    icon = project_page(page, live_server, world, width, "Status")
    tip = hover(page, icon)
    found = tip.evaluate(NAMES_COVERED)
    assert found["met"] > 0 and found["covered"] == [], found
    head, box = head_of(icon), tip.bounding_box()
    assert box["x"] + box["width"] > head["x"], "at the left of its column"


def test_a_slow_hand_keeps_the_window_down_the_column(page, live_server, world):  # noqa: F811
    icon = status_list(page, live_server, (1440, 900))
    tip = hover(page, icon)
    start, head, box = icon.bounding_box(), head_of(icon), tip.bounding_box()
    x, y = start["x"] + start["width"] / 2, start["y"] + start["height"] / 2
    low = box["y"] + box["height"] - 10
    path = [(x, y + (low - y) * step / 10) for step in range(1, 11)]
    path += [(x + (box["x"] + 20 - x) * step / 5, low) for step in range(1, 6)]
    for at in path:  # some 3 s
        page.mouse.move(*at)
        page.wait_for_timeout(200)
        expect(tip).to_be_visible()
    page.mouse.move(x, low)  # back into the column, and out of it on the other side
    page.mouse.move(head["x"] - 30, low, steps=3)
    expect(tip).to_have_count(0, timeout=2_000)


# the width of the help window in every frame of its first second
WIDTHS = """() => {
  window.widths = [];
  const read = () => {
    const tip = document.querySelector('[role=tooltip]');
    if (tip) window.widths.push(Math.round(tip.getBoundingClientRect().width));
    if (window.widths.length < 60) requestAnimationFrame(read);
  };
  requestAnimationFrame(read);
}"""


def test_a_short_help_at_the_edge_keeps_its_width(page, live_server, world):  # noqa: F811
    icon = project_page(page, live_server, world, 1280, "Incidents")
    page.evaluate(WIDTHS)
    hover(page, icon)
    page.wait_for_function("() => window.widths.length >= 60", timeout=SLOW)
    widths = page.evaluate("window.widths")
    assert len(set(widths)) == 1, widths


SCROLL = """e => {
  let p = e.parentElement;
  while (p && !(p.scrollHeight > p.clientHeight + 4
                && /auto|scroll/.test(getComputedStyle(p).overflowY))) p = p.parentElement;
  p = p || document.scrollingElement;
  p.scrollTop += 60;
  return p.scrollTop;
}"""


def test_a_scroll_without_the_wheel_closes_the_held_window(page, live_server, world):  # noqa: F811
    icon = status_list(page, live_server, (1440, 300))
    tip = hover(page, icon)
    start, head = icon.bounding_box(), head_of(icon)
    page.mouse.move(start["x"] + 3, head["y"] + head["height"] + 20, steps=4)  # held in the column
    expect(tip).to_be_visible()
    assert icon.evaluate(SCROLL) > 0, "nothing scrolled"
    expect(tip).to_have_count(0, timeout=2_000)
