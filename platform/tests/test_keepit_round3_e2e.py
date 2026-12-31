"""The repair round after `keepit` was used by hand: a resting pointer in the list of names,
messages over a window, the moment between "Reset sign-in" and its link, reloading, Ctrl K over a
window, the selection colour and how long a link works."""

import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.tests.outbox_helpers import committed

from .test_chatter_e2e import world as world
from .test_keepit_e2e import ANSWER, CLIPBOARD, SEARCH, visit
from .test_keepit_repairs_e2e import reset_sign_in
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

# whether the browser would ask before this page is reloaded or closed
ASKS = "() => !window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
# from now on, note whether there is any moment without a window
WATCH = """() => {
  window.unguarded = false;
  new MutationObserver(() => {
    if (!document.querySelector('[role=dialog]')) window.unguarded = true;
  }).observe(document.body, {childList: true, subtree: true});
}"""
# the contrast of the selection colour with the ground of the field
CONTRAST = """field => {
  const light = colour => {
    const [r, g, b] = colour.match(/[\\d.]+/g).slice(0, 3).map(c => {
      const v = c / 255;
      return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05;
  };
  const clear = c => c === 'transparent' || c === 'rgba(0, 0, 0, 0)';
  let ground = field;
  while (clear(getComputedStyle(ground).backgroundColor)) ground = ground.parentElement;
  const a = light(getComputedStyle(field, '::selection').backgroundColor);
  const b = light(getComputedStyle(ground).backgroundColor);
  return Math.max(a, b) / Math.min(a, b);
}"""


@pytest.mark.parametrize("width,height", [(375, 800), (1440, 600)])
def test_only_a_pointer_that_moves_marks_a_name(
    page: Any, live_server: Any, world: Any, width: int, height: int
) -> None:
    visit(page, live_server, world.admin, f"/clients/{world.a.client.pk}", width, height)
    page.get_by_role("button", name="Send message", exact=True).click()
    page.keyboard.type("Look @")
    names = page.get_by_role("listbox", name="People to mention").get_by_role("option")
    expect(names.nth(1)).to_be_visible(timeout=ANSWER)
    page.wait_for_timeout(300)
    spot = names.nth(1).bounding_box()
    assert spot
    page.keyboard.press("Escape")
    expect(names).to_have_count(0)
    # the pointer rests where the second name will be
    page.mouse.move(spot["x"] + spot["width"] / 2, spot["y"] + spot["height"] / 2)
    page.keyboard.type(" @")
    expect(names.nth(1)).to_be_visible(timeout=ANSWER)
    page.wait_for_timeout(500)
    expect(names.first).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowUp")
    expect(names.last).to_have_attribute("aria-selected", "true")
    page.mouse.move(spot["x"] + 5, spot["y"] + spot["height"] / 2)  # now it moves
    expect(names.nth(1)).to_have_attribute("aria-selected", "true")


def link_window(page: Page, server: Any, ui_world: Any, width: int = 1440) -> Any:
    confirm = reset_sign_in(page, server, ui_world, width)
    confirm.get_by_role("button", name="Reset sign-in", exact=True).click()
    window = page.get_by_role("dialog", name="New sign-in link", exact=True)
    expect(window.get_by_role("textbox", name="Link")).to_be_visible(timeout=ANSWER)
    return window


@pytest.mark.parametrize("width", [1440, 375])
def test_a_message_over_a_window_is_part_of_neither_outside(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    page.add_init_script(CLIPBOARD["refused"])
    window = link_window(page, live_server, ui_world, width)
    window.get_by_role("button", name="Copy link").click()
    cross = page.get_by_role("button", name=re.compile("^Dismiss: Could not copy"))
    expect(cross).to_be_visible()
    page.keyboard.press("F6")  # the keyboard reaches the newest first
    expect(cross).to_be_focused()
    # and on through older messages ("Sign-in reset." if it is still there) back into the window
    for _ in range(3):
        page.keyboard.press("F6")
        if window.evaluate("w => w.contains(document.activeElement)"):
            break
    assert window.evaluate("w => w.contains(document.activeElement)")
    cross.click()
    expect(cross).to_have_count(0)
    expect(window).to_be_visible()


def test_a_reload_asks_while_a_link_is_shown(page: Any, live_server: Any, ui_world: Any) -> None:
    window = link_window(page, live_server, ui_world)
    assert page.evaluate(ASKS)
    window.get_by_role("button", name="Done", exact=True).click()
    expect(window).to_have_count(0)
    assert not page.evaluate(ASKS)


def test_a_reload_asks_while_a_message_is_half_written(
    page: Any, live_server: Any, world: Any
) -> None:
    visit(page, live_server, world.admin, f"/clients/{world.a.client.pk}", 1440)
    page.get_by_role("button", name="Send message", exact=True).click()
    box = page.get_by_role("textbox", name="Message", exact=True)
    expect(box).to_be_focused()
    assert not page.evaluate(ASKS)
    box.fill("half written")
    assert page.evaluate(ASKS)
    # kept for this record while another page is shown
    page.locator("header").get_by_role("link", name="Clients", exact=True).click()
    expect(box).to_have_count(0)
    assert page.evaluate(ASKS)
    page.go_back()
    expect(box).to_have_value("half written")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(box).to_have_count(0, timeout=ANSWER)
    assert not page.evaluate(ASKS)


def test_ctrl_k_does_nothing_over_a_window(page: Any, live_server: Any, ui_world: Any) -> None:
    window = link_window(page, live_server, ui_world)
    page.keyboard.press("Control+k")
    page.wait_for_timeout(1500)
    expect(page.get_by_role("combobox", name=SEARCH)).to_have_count(0)
    assert window.evaluate("w => w.contains(document.activeElement)")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_selection_is_seen_and_the_link_says_how_long_it_works(
    page: Any, live_server: Any, ui_world: Any, theme: str
) -> None:
    page.emulate_media(color_scheme=theme)
    window = link_window(page, live_server, ui_world)
    link = window.get_by_role("textbox", name="Link")
    assert link.evaluate(CONTRAST) >= 3
    expect(window).to_contain_text(
        re.compile(r"The link works once and expires at \d{1,2} \w+ \d{4}, \d\d:\d\d\.")
    )


def test_the_question_stays_until_the_link_stands(
    page: Any, live_server: Any, ui_world: Any
) -> None:
    confirm = reset_sign_in(page, live_server, ui_world, 1440)
    address = page.url
    held: list[Any] = []
    page.route("**/actions/reset_sign_in", lambda route: held.append(route))
    page.evaluate(WATCH)
    confirm.get_by_role("button", name="Reset sign-in", exact=True).click()
    page.wait_for_timeout(1000)
    page.go_back()
    page.keyboard.press("Escape")
    page.mouse.click(4, 4)
    page.wait_for_timeout(2000)
    expect(confirm).to_be_visible()
    held[0].continue_()
    window = page.get_by_role("dialog", name="New sign-in link", exact=True)
    expect(window.get_by_role("textbox", name="Link")).to_be_visible(timeout=ANSWER)
    assert not page.evaluate("window.unguarded")
    assert page.url == address


@pytest.mark.parametrize(
    "failure,said",
    [
        ("no answer", "No answer came, so it is not known whether this was done."),
        ("refused", "This was not done."),
    ],
)
def test_a_reset_that_fails_says_whether_it_was_done(
    page: Any, live_server: Any, ui_world: Any, failure: str, said: str
) -> None:
    confirm = reset_sign_in(page, live_server, ui_world, 1440)
    page.route(
        "**/actions/reset_sign_in",
        lambda route: (
            route.abort() if failure == "no answer" else route.fulfill(status=500, body="{}")
        ),
    )
    confirm.get_by_role("button", name="Reset sign-in", exact=True).click()
    expect(page.get_by_text(said)).to_be_visible(timeout=ANSWER)
