"""The last round of `keepit`: the list of names on a phone, the link of "Reset sign-in", the line
after a refused copy, the search's edges and the focus after Done."""

import re
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from base.accounts.models import User
from base.tests.outbox_helpers import committed

from . import chatter_world as cw
from .test_chatter_e2e import world as world
from .test_keepit_e2e import (
    ANSWER,
    CLIPBOARD,
    ONCE,
    SELECTED,
    open_search,
    results,
    visit,
)
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

SIZES = [(375, 600), (375, 800), (1440, 600), (1800, 900)]
# the list, the field, the window and the lower edge of what stays stuck at the top
PLACE = """() => {
  const rect = e => e.getBoundingClientRect();
  const list = document.querySelector('[role=listbox][aria-label="People to mention"]');
  const stuck = [document.querySelector('header'), document.querySelector('[data-page-frame]')];
  return {
    list: rect(list.parentElement).toJSON(),
    box: rect(document.querySelector('textarea[aria-label=Message]')).toJSON(),
    stuck: Math.max(...stuck.filter(Boolean).map(e => rect(e).bottom)),
    width: document.documentElement.clientWidth,
    height: innerHeight,
  };
}"""
# whether anything of the list shows over the header
OVER_HEADER = """() => {
  const list = document.querySelector('[role=listbox][aria-label="People to mention"]');
  const r = list.parentElement.getBoundingClientRect();
  const header = document.querySelector('header');
  const bottom = Math.min(r.bottom, header.getBoundingClientRect().bottom);
  for (let y = Math.max(r.top, 0) + 2; y < bottom - 2; y += 4)
    for (let x = r.left + 2; x < r.right - 2; x += 12)
      if (list.parentElement.contains(document.elementFromPoint(x, y))) return true;
  return false;
}"""


def at_the_field(at: dict[str, Any]) -> None:
    """The list stands at the field, on the roomier side, clear of the header and the window."""
    listed, box = at["list"], at["box"]
    above, below = box["top"] - at["stuck"], at["height"] - box["bottom"]
    if below >= above:
        assert abs(listed["top"] - box["bottom"]) <= 1, at
    else:
        assert abs(listed["bottom"] - box["top"]) <= 1, at
    assert listed["top"] >= at["stuck"] - 1, at
    assert listed["bottom"] <= at["height"] + 1, at
    assert listed["left"] >= 0 and listed["right"] <= at["width"], at


@pytest.mark.parametrize("width,height", SIZES)
def test_the_list_of_names_stays_at_the_field_and_clear_of_the_header(
    page: Any, live_server: Any, world: Any, width: int, height: int
) -> None:
    for number in range(20):
        cw.staff(f"person{number:02}", world.a.client)
    visit(page, live_server, world.admin, f"/clients/{world.a.client.pk}", width, height)
    page.get_by_role("button", name="Send message", exact=True).click()
    box = page.get_by_role("textbox", name="Message", exact=True)
    expect(box).to_be_focused()
    page.keyboard.type("Look ")
    page.wait_for_timeout(300)
    y = page.evaluate("scrollY")
    page.keyboard.type("@")
    names = page.get_by_role("listbox", name="People to mention")
    expect(names).to_be_visible(timeout=ANSWER)
    page.wait_for_timeout(300)
    assert page.evaluate("scrollY") == y
    at_the_field(page.evaluate(PLACE))
    # every name can be reached: the list scrolls inside itself, the page does not
    page.keyboard.press("ArrowUp")  # the last one
    last = names.get_by_role("option").last
    expect(last).to_have_attribute("aria-selected", "true")
    page.wait_for_timeout(300)
    assert page.evaluate("scrollY") == y
    listed, row = page.evaluate(PLACE)["list"], last.bounding_box()
    assert row and row["y"] >= listed["top"] - 1
    assert row["y"] + row["height"] <= listed["bottom"] + 1
    assert names.evaluate("list => list.scrollHeight > list.clientHeight")
    # scrolled so the field is under the header: the list goes with it, not over the header
    start = page.evaluate("scrollY")
    page.evaluate("by => scrollBy(0, by)", page.evaluate(PLACE)["box"]["bottom"] - 20)
    page.wait_for_timeout(300)
    assert not page.evaluate(OVER_HEADER)
    page.evaluate("y => scrollTo(0, y)", start)
    page.wait_for_timeout(300)
    expect(names).to_be_visible()
    expect(box).to_have_value("Look @")
    at_the_field(page.evaluate(PLACE))


def signed_in_person(name: str = "amina") -> User:
    return User.objects.create_user(
        username=name, email=f"{name}@example.com", password="correct horse battery staple 42"
    )


def reset_sign_in(page: Page, server: Any, ui_world: Any, width: int) -> Locator:
    """The record's menu, "Reset sign-in": the confirmation, not yet confirmed."""
    person = signed_in_person()
    visit(page, server, ui_world["users"]["administrator"], f"/access/{person.pk}", width)
    gear = page.get_by_role("button", name=re.compile("Actions|More actions|Record actions"))
    gear.first.click()
    page.get_by_role("menuitem", name="Reset sign-in").click()
    return page.get_by_role("dialog", name="Reset sign-in?", exact=True)


@pytest.mark.parametrize("width", [1440, 375])
def test_reset_sign_in_shows_the_new_link_once(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    page.add_init_script(CLIPBOARD["refused"])
    confirm = reset_sign_in(page, live_server, ui_world, width)
    expect(confirm).to_contain_text(
        "You get a new link to send them, with which they set a password."
    )
    confirm.get_by_role("button", name="Reset sign-in", exact=True).click()
    window = page.get_by_role("dialog", name="New sign-in link", exact=True)
    expect(window).to_contain_text(
        "Send this link to amina. It is shown only now; after you close this window it cannot "
        "be shown again.",
        timeout=ANSWER,
    )
    link = window.get_by_role("textbox", name="Link", exact=True)
    url = link.input_value()
    assert "/invite/" in url
    window.get_by_role("button", name="Copy link", exact=True).click()
    said = page.get_by_text("Could not copy. The link is selected, copy it from there.")
    expect(said.first).to_be_visible()
    assert link.evaluate(SELECTED)
    page.mouse.click(4, 4)
    page.keyboard.press("Escape")
    page.go_back()
    page.wait_for_timeout(500)
    expect(link).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(1)
    window.get_by_role("button", name="Done", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    gear = page.get_by_role("button", name=re.compile("Actions|More actions|Record actions"))
    expect(gear.first).to_be_focused()
    # the person opens the link: the page for a new password
    other = page.context.browser.new_context().new_page()
    other.goto(live_server.url + "/invite/" + url.rsplit("/", 1)[1])
    expect(other.get_by_role("heading", name="Set your password")).to_be_visible(timeout=ANSWER)
    other.context.close()


def test_a_reset_that_fails_shows_no_link(page: Any, live_server: Any, ui_world: Any) -> None:
    confirm = reset_sign_in(page, live_server, ui_world, 1440)
    page.route("**/actions/reset_sign_in", lambda route: route.fulfill(status=500, body="{}"))
    confirm.get_by_role("button", name="Reset sign-in", exact=True).click()
    page.wait_for_timeout(1500)
    settled(page)
    expect(page.get_by_role("dialog", name="New sign-in link")).to_have_count(0)
    expect(page.get_by_text("Sign-in reset.")).to_have_count(0)


def test_without_the_right_there_is_no_reset_button(
    page: Any, live_server: Any, ui_world: Any
) -> None:
    person = signed_in_person()
    authenticate(page, live_server, ui_world["users"]["functional_consultant"])
    page.goto(f"{live_server.url}/access/{person.pk}")
    # not even the person's page; the action itself answers 403 (test_reset_sign_in.py)
    expect(page.get_by_role("heading", name="Page not found")).to_be_visible(timeout=ANSWER)
    expect(page.get_by_text("Reset sign-in")).to_have_count(0)


@pytest.mark.parametrize("width", [1440, 375])
@pytest.mark.parametrize("window", ONCE)
def test_after_done_the_focus_is_on_the_button_in_its_place(
    page: Any, live_server: Any, ui_world: Any, window: str, width: int
) -> None:
    start, make, label, _copy, _what = ONCE[window]
    dialog = start(page, live_server, ui_world, width)
    dialog.get_by_role("button", name=make, exact=True).click()
    expect(dialog.get_by_role("textbox", name=label, exact=True)).to_be_visible(timeout=ANSWER)
    dialog.get_by_role("button", name="Done", exact=True).click()
    expect(dialog).to_have_count(0)
    after = {"invitation": "Create new invitation link", "token": "Issue token"}[window]
    expect(page.get_by_role("button", name=after, exact=True)).to_be_focused()


@pytest.mark.parametrize("width", [320, 375, 768, 1440])
def test_the_search_results_have_the_edges_of_their_field(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    admin = ui_world["users"]["administrator"]
    visit(page, live_server, admin, "/environments?view=list", width, 500)
    field = open_search(page, "keys", width)
    page.keyboard.type("Acme")
    expect(results(page)).to_be_visible(timeout=ANSWER)
    page.wait_for_timeout(300)
    popup = results(page).locator("xpath=../..").bounding_box()
    # the field a person sees: the box around the input
    edge = field.evaluate(
        """input => { let e = input;
          while (!parseFloat(getComputedStyle(e).borderLeftWidth)
                 && getComputedStyle(e).backgroundColor === 'rgba(0, 0, 0, 0)') e = e.parentElement;
          return e.getBoundingClientRect().toJSON(); }"""
    )
    assert popup
    assert abs(popup["x"] - edge["left"]) < 0.5, (popup, edge)
    assert abs(popup["x"] + popup["width"] - edge["right"]) < 0.5, (popup, edge)


@pytest.mark.parametrize("width", [1440, 375])
def test_after_done_on_the_install_window_the_focus_is_back_on_new(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    visit(page, live_server, ui_world["users"]["administrator"], "/hosts?view=card", width)
    new = page.get_by_role("button", name="New", exact=True)
    new.click()
    dialog = page.get_by_role("dialog", name="Add server")
    dialog.get_by_role("textbox", name="Name", exact=True).fill("salalah-1")
    dialog.get_by_role("button", name="Create", exact=True).click()
    expect(page.locator("[data-install-token]")).to_be_visible(timeout=ANSWER)
    page.get_by_role("dialog").get_by_role("button", name="Done", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(new).to_be_focused()
