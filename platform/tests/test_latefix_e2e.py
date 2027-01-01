"""A scroll of the page does not close the search panel: Odoo's search menu stays open and stays at
its search box. Everything else closes it as before."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tests.outbox_helpers import committed

from .test_pagetop_e2e import open_page
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page  # noqa: PLC0414
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]

# from the bottom of the search box to the top of the panel, and where the box itself stands
PLACE = """() => { const box = document.querySelector('#list-search').parentElement
    .getBoundingClientRect(), panel = document.querySelector('#list-search-panel').parentElement
    .getBoundingClientRect();
  return { gap: panel.top - box.bottom, side: panel.left - box.left, box: box.top, y: scrollY } }"""


def begin_filter(page: Any, live_server: Any, ui_world: Any, width: int = 1440) -> tuple[Any, Any]:
    open_page(page, live_server, ui_world, "/environments?view=list", width)
    page.get_by_role("button", name="Search options", exact=True).click()
    panel = page.get_by_role("dialog", name="Search options", exact=True)
    panel.get_by_role("button", name="Add custom filter", exact=True).click()
    choose(page, "Field", "Client")
    value = panel.get_by_role("combobox", name="Value", exact=True)
    # a list closes when the page scrolls under it: the scroll of the click itself comes first
    value.scroll_into_view_if_needed()
    page.wait_for_timeout(300)
    value.click()
    page.get_by_role("option", name="Acme Trading").click()
    expect(value).to_have_value("Acme Trading")
    return panel, value


def scroll_page(page: Any) -> None:
    page.evaluate(
        "new Promise(done => { addEventListener('scroll', () => done(), "
        "{once: true}); scrollBy(0, 120) })"
    )


def assert_at_its_box(now: dict[str, float]) -> None:
    assert abs(now["gap"] - 8) <= 1 and abs(now["side"]) <= 1, now  # under it, left edges level


@pytest.mark.parametrize("width", [1440, 375])
def test_the_wheel_leaves_the_panel_open_at_its_search_box(page, live_server, ui_world, width):
    panel, value = begin_filter(page, live_server, ui_world, width)
    before = page.evaluate(PLACE)
    page.mouse.move(width - 3, 790)
    page.mouse.wheel(0, 120)
    page.wait_for_function("y => scrollY > y", arg=before["y"])
    page.wait_for_timeout(300)  # a closing panel would be gone by now
    expect(value).to_have_value("Acme Trading")
    after = page.evaluate(PLACE)
    print(f"width={width} before={before} after={after}")
    assert_at_its_box(before)
    assert_at_its_box(after)
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    assert_at_its_box(page.evaluate(PLACE))
    page.evaluate("y => scrollTo(0, y)", after["y"])
    panel.get_by_role("button", name="Apply filter", exact=True).click()
    page.wait_for_url("**domain=*")


def test_bringing_apply_into_view_and_pressing_it_filters(page, live_server, ui_world):
    panel, _ = begin_filter(page, live_server, ui_world)
    apply = panel.get_by_role("button", name="Apply filter", exact=True)
    scroll_page(page)  # further down, so that bringing Apply to the window's end has to scroll
    page.wait_for_timeout(300)
    before = page.evaluate("scrollY")
    apply.evaluate("button => button.scrollIntoView({block: 'end', inline: 'end'})")
    page.wait_for_function("y => scrollY !== y", arg=before)
    page.wait_for_timeout(300)
    apply.click(timeout=5000)
    page.wait_for_url("**domain=*")


@pytest.mark.parametrize("scrolled", [False, True])
@pytest.mark.parametrize("way", ["escape", "press", "focus", "back", "button", "dismiss"])
def test_the_panel_still_closes(page, live_server, ui_world, way, scrolled):
    panel, value = begin_filter(page, live_server, ui_world)
    if scrolled:
        scroll_page(page)
        page.wait_for_timeout(300)
        expect(value).to_have_value("Acme Trading")
    if way == "escape":
        value.press("Escape")  # the first press may only shut the value's own list
        if panel.is_visible():
            value.press("Escape")
    elif way == "press":
        page.mouse.click(1437, 400)
    elif way == "focus":
        page.evaluate("document.querySelector('header a[href]').focus({preventScroll: true})")
    elif way == "dismiss":  # the hidden button a screen reader finds at the panel's end
        page.get_by_role("button", name="Dismiss").last.evaluate("button => button.click()")
    elif way == "back":
        page.go_back()
    else:
        page.evaluate("scrollTo(0, 0)")
        page.get_by_role("button", name="Search options", exact=True).click()
    expect(panel).to_have_count(0)
    assert "/environments" in page.url


# the room between the box and the panel in every painted frame, until __stop
EVERY_FRAME = """() => { window.__frames = []; window.__stop = false; const look = () => {
  const panel = document.querySelector('#list-search-panel'), box = document
    .querySelector('#list-search').parentElement.getBoundingClientRect();
  __frames.push([panel ? panel.parentElement.getBoundingClientRect().top - box.bottom : null,
    scrollY]);
  if (!window.__stop) requestAnimationFrame(look) }; requestAnimationFrame(look) }"""


@pytest.mark.parametrize("width", [1440, 375])
def test_the_panel_hangs_on_its_box_in_every_frame(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    begin_filter(page, live_server, ui_world, width)
    page.mouse.move(width - 3, 790)
    page.evaluate(EVERY_FRAME)
    for step, times in ((30, 10), (-30, 10), (300, 3), (-300, 3)):
        for _ in range(times):
            page.mouse.wheel(0, step)
            page.wait_for_timeout(80)
    page.wait_for_timeout(300)
    page.evaluate("window.__stop = true")
    frames = page.evaluate("window.__frames")
    assert max(y for _, y in frames) > 200  # the page did move
    assert all(gap is not None for gap, _ in frames)  # and the panel stood all along
    worst = max((gap for gap, _ in frames), key=lambda gap: abs(gap - 8))
    assert abs(worst - 8) <= 1, f"{worst} px between box and panel in one of {len(frames)} frames"


@pytest.mark.parametrize("way", ["escape", "press"])
def test_closing_the_panel_leaves_the_page_where_it_stands(
    page: Any, live_server: Any, ui_world: Any, way: str
) -> None:
    panel, value = begin_filter(page, live_server, ui_world)
    page.evaluate("scrollTo(0, 150)")
    page.wait_for_function("scrollY === 150")
    if way == "escape":
        value.press("Escape")
    else:
        page.mouse.click(1437, 400)
    expect(panel).to_have_count(0)
    expect(page.get_by_role("combobox", name="Search this list")).to_be_focused()
    assert page.evaluate("scrollY") == 150
