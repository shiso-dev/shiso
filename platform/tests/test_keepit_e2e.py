"""What was typed or shown once is not lost (polish30 `keepit`): the search on a scrolled page, the
list of names behind @, a found result that opens, copying where the browser will not, and the
windows that show a link or a token once."""

import re
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from base.accounts.models import User
from base.tests.outbox_helpers import committed

from . import chatter_world as cw
from .test_chatter_e2e import world as world
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5c3a_e2e import found as found
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

WIDTHS = [1440, 375]
SEARCH = "Search projects, servers and everything else"
ANSWER = 30_000  # ms for what the server makes, on a busy machine
# the two ways a browser does not copy: plain http has no clipboard, and a browser may refuse
CLIPBOARD = {
    "missing": "Object.defineProperty(navigator, 'clipboard', {value: undefined})",
    "refused": "Object.defineProperty(navigator, 'clipboard', {value: {writeText: "
    "() => Promise.reject(new DOMException('no', 'NotAllowedError'))}})",
}
SELECTED = """input => input === document.activeElement && input.selectionStart === 0
  && input.selectionEnd === input.value.length && input.value.length > 0"""


def visit(page: Page, server: Any, user: User, path: str, width: int, height: int = 800) -> None:
    authenticate(page, server, user)
    page.set_viewport_size({"width": width, "height": height})
    page.goto(server.url + path)
    settled(page)


def scrolled(page: Page, by: int = 600) -> int:
    """Scroll down by `by` px, or as far as the page goes if it is shorter."""
    page.evaluate("y => scrollTo(0, y)", by)
    page.wait_for_timeout(200)
    y: int = page.evaluate("scrollY")
    assert y > 100, "the page does not scroll"
    return y


def gap(page: Page, box: Locator, hung: Locator) -> float:
    a, b = box.bounding_box(), hung.bounding_box()
    assert a and b
    return float(b["y"] - (a["y"] + a["height"]))


def results(page: Page) -> Locator:
    return page.get_by_role("listbox", name="Search results", exact=True)


def open_search(page: Page, way: str, width: int) -> Locator:
    field = page.get_by_role("combobox", name=SEARCH)
    if way == "keys":
        page.keyboard.press("Control+k")
    elif width > 720:
        # a real click: `click()` would first scroll the stuck button "into view" by itself
        spot = page.get_by_role("button", name="Search", exact=True).bounding_box()
        assert spot
        page.mouse.click(spot["x"] + spot["width"] / 2, spot["y"] + spot["height"] / 2)
    else:  # a phone has the field itself
        field.click()
    return field


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("way", ["press", "keys"])
def test_search_opens_on_a_scrolled_list_and_keeps_what_is_typed(
    page: Any, live_server: Any, ui_world: Any, way: str, width: int
) -> None:
    admin = ui_world["users"]["administrator"]
    visit(page, live_server, admin, "/environments?view=list", width, 500)
    y = scrolled(page)
    field = open_search(page, way, width)
    page.keyboard.type("Acme")
    expect(field).to_be_focused()
    expect(field).to_have_value("Acme")
    expect(results(page)).to_be_visible(timeout=ANSWER)
    expect(page.get_by_role("option").filter(has_text="Acme Trading").first).to_be_visible(
        timeout=ANSWER
    )
    page.wait_for_timeout(300)  # a closing menu would be gone by now
    expect(results(page)).to_be_visible(timeout=ANSWER)
    assert page.evaluate("scrollY") == y


@pytest.mark.parametrize("width", WIDTHS)
def test_the_search_results_stay_at_their_field_while_the_page_moves(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    admin = ui_world["users"]["administrator"]
    visit(page, live_server, admin, "/environments?view=list", width, 500)
    field = open_search(page, "keys", width)
    page.keyboard.type("Acme")
    popup = results(page).locator("xpath=../..")
    expect(results(page)).to_be_visible(timeout=ANSWER)
    before = gap(page, field, popup)
    for step in (300, -100):
        y = page.evaluate("scrollY")
        page.mouse.move(width - 3, 490)
        page.mouse.wheel(0, step)
        page.wait_for_function("y => scrollY !== y", arg=y)
        page.wait_for_timeout(300)
        expect(results(page)).to_be_visible(timeout=ANSWER)
        assert abs(gap(page, field, popup) - before) <= 1


@pytest.mark.parametrize("way", ["escape", "press", "back"])
def test_the_search_still_closes_after_a_scroll(
    page: Any, live_server: Any, ui_world: Any, way: str
) -> None:
    admin = ui_world["users"]["administrator"]
    visit(page, live_server, admin, "/environments?view=list", 1440, 500)
    open_search(page, "press", 1440)
    page.keyboard.type("Acme")
    expect(results(page)).to_be_visible(timeout=ANSWER)
    y = scrolled(page, 300)
    expect(results(page)).to_be_visible(timeout=ANSWER)
    if way == "escape":
        page.keyboard.press("Escape")
        expect(page.get_by_role("button", name="Search", exact=True)).to_be_focused()
    elif way == "press":
        page.mouse.click(5, 490)
    else:
        page.go_back()
    expect(results(page)).to_have_count(0)
    assert "/environments" in page.url
    if way != "back":
        assert page.evaluate("scrollY") == y


# from 1534 px the chatter stands beside the form and stays put while the page moves
@pytest.mark.parametrize("width", [1800, *WIDTHS])
@pytest.mark.parametrize("way", ["escape", "press", "back"])
def test_the_names_behind_at_stay_open_while_the_page_moves(
    page: Any, live_server: Any, world: Any, way: str, width: int
) -> None:
    visit(page, live_server, world.admin, f"/clients/{world.a.client.pk}", width, 500)
    page.get_by_role("button", name="Send message", exact=True).click()
    box = page.get_by_role("textbox", name="Message", exact=True)
    expect(box).to_be_focused()
    page.keyboard.type("Look @am")
    names = page.get_by_role("listbox", name="People to mention")
    popup = names.locator("xpath=..")
    expect(names).to_be_visible(timeout=ANSWER)
    before = gap(page, box, popup)
    y = page.evaluate("scrollY")
    page.mouse.move(3, 250)
    page.mouse.wheel(0, -80 if y else 80)
    page.wait_for_function("y => scrollY !== y", arg=y)
    page.wait_for_timeout(300)
    expect(names).to_be_visible(timeout=ANSWER)
    assert abs(gap(page, box, popup) - before) <= 1
    if way == "escape":
        page.keyboard.press("Escape")
        expect(box).to_be_focused()
    elif way == "press":
        page.mouse.click(3, 250)
    else:
        page.go_back()
    expect(names).to_have_count(0)
    assert f"/clients/{world.a.client.pk}" in page.url
    cw.entries(world.a.client)  # nothing was sent by any of it


@pytest.mark.parametrize("width", WIDTHS)
def test_a_consultant_is_not_offered_what_has_no_page(
    page: Any, live_server: Any, found: Any, ui_world: Any, width: int
) -> None:
    visit(page, live_server, ui_world["users"]["functional_consultant"], "/projects", width)
    open_search(page, "keys", width)
    page.keyboard.type("acme_live")
    page.get_by_role("option").filter(has_text="acme_live").first.click()
    page.wait_for_url("**view=workspace**")
    settled(page)
    expect(page.get_by_role("heading", name="Page not found")).to_have_count(0)
    open_search(page, "keys", width)
    page.keyboard.type("odoo-shared")
    expect(page.get_by_text("Nothing matches this search.")).to_be_visible()


@pytest.mark.parametrize("width", WIDTHS)
def test_each_kind_of_result_opens_its_page(
    page: Any, live_server: Any, found: Any, ui_world: Any, width: int
) -> None:
    visit(page, live_server, ui_world["users"]["administrator"], "/projects", width)
    for query, group in (
        ("Acme", "Clients"),
        ("Acme", "Projects"),
        ("Acme", "Environments"),
        ("alpha-host", "Servers"),
        ("odoo-shared", "Found items"),
        ("environment", "Operations"),
        ("session", "Settings"),
    ):
        open_search(page, "keys", width).fill("")  # a phone keeps what was typed before
        page.keyboard.type(query)
        heading = results(page).locator("h3", has_text=group)
        expect(heading).to_be_visible(timeout=ANSWER)
        start = page.url
        heading.locator("xpath=following-sibling::*[@role='option']").first.click()
        page.wait_for_function("start => location.href !== start", arg=start)
        settled(page)
        expect(page.get_by_role("heading", name="Page not found")).to_have_count(0)


def invite(page: Page, server: Any, ui_world: Any, width: int) -> Locator:
    person = User.objects.create(username="amina", email="amina@example.com", is_active=False)
    person.set_unusable_password()
    person.save()
    visit(page, server, ui_world["users"]["administrator"], f"/access/{person.pk}", width)
    page.get_by_role("button", name="Create invitation link", exact=True).click()
    return page.get_by_role("dialog", name="Invitation link", exact=True)


def token(page: Page, server: Any, ui_world: Any, width: int) -> Locator:
    admin = ui_world["users"]["administrator"]
    visit(page, server, admin, "/service-accounts", width)
    page.get_by_role("button", name="New", exact=True).click()
    page.get_by_role("textbox", name="Name").fill("ci")
    page.get_by_role("combobox", name="Owner", exact=True).fill("u4a-admin")
    page.get_by_role("option", name="u4a-administrator").click()
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url(re.compile(r"/service-accounts/\d+$"))
    settled(page)
    page.get_by_role("button", name="Issue token", exact=True).click()
    return page.get_by_role("dialog", name="Issue token")


ONCE = {
    "invitation": (invite, "Create link", "Link", "Copy link", "link"),
    "token": (token, "Issue", "Token", "Copy token", "token"),
}


def done(page: Page, dialog: Locator, window: str) -> None:
    dialog.get_by_role("button", name="Done", exact=True).click()
    if window == "token":  # nothing was copied, so it asks once
        ask = page.get_by_role("dialog", name="Close without copying the token?")
        ask.get_by_role("button", name="Close anyway", exact=True).click()


def swipe_down(page: Page, dialog: Locator) -> None:
    dialog.get_by_role("heading").evaluate(
        """head => { const at = (type, y, to = window) => to.dispatchEvent(new PointerEvent(type,
          {bubbles: true, pointerType: 'touch', button: 0, clientX: 100, clientY: y}));
          at('pointerdown', 100, head); at('pointermove', 400); at('pointerup', 700); }"""
    )


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("clipboard", CLIPBOARD)
@pytest.mark.parametrize("window", ONCE)
def test_a_value_the_browser_will_not_copy_is_selected(
    page: Any, live_server: Any, ui_world: Any, window: str, clipboard: str, width: int
) -> None:
    page.add_init_script(CLIPBOARD[clipboard])
    start, make, label, copy, what = ONCE[window]
    dialog = start(page, live_server, ui_world, width)
    dialog.get_by_role("button", name=make, exact=True).click()
    value = dialog.get_by_role("textbox", name=label, exact=True)
    expect(value).to_be_visible(timeout=ANSWER)
    dialog.get_by_role("button", name=copy, exact=True).click()
    said = page.get_by_text(
        f"Could not copy. The {what} is selected, copy it from there.", exact=True
    )
    expect(said.first).to_be_visible()
    assert value.evaluate(SELECTED)
    expect(page.get_by_role("dialog")).to_have_count(1)  # no error window on top


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("window", ONCE)
def test_a_value_shown_once_closes_only_with_done_or_the_cross(
    page: Any, live_server: Any, ui_world: Any, window: str, width: int
) -> None:
    start, make, label, _copy, _what = ONCE[window]
    dialog = start(page, live_server, ui_world, width)
    dialog.get_by_role("button", name=make, exact=True).click()
    value = dialog.get_by_role("textbox", name=label, exact=True)
    expect(value).to_be_visible(timeout=ANSWER)
    at = page.url
    page.mouse.click(4, 4)  # beside it
    page.keyboard.press("Escape")
    value.focus()
    page.keyboard.press("Escape")
    swipe_down(page, dialog)
    page.go_back()
    page.wait_for_timeout(500)
    expect(value).to_be_visible(timeout=ANSWER)
    expect(page.get_by_role("dialog")).to_have_count(1)  # and Back asks nothing
    assert page.url == at
    done(page, dialog, window)
    expect(dialog).to_have_count(0)


@pytest.mark.parametrize("way", ["cross", "escape", "beside", "back"])
@pytest.mark.parametrize("window", ONCE)
def test_before_the_value_is_made_the_window_closes_as_every_other(
    page: Any, live_server: Any, ui_world: Any, window: str, way: str
) -> None:
    dialog = ONCE[window][0](page, live_server, ui_world, 1440)
    expect(dialog).to_be_visible()
    if way == "cross":
        dialog.get_by_role("button", name="Close", exact=True).click()
    elif way == "escape":
        page.keyboard.press("Escape")
    elif way == "beside":
        page.mouse.click(4, 4)
    else:
        page.go_back()
    expect(dialog).to_have_count(0)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_cross_closes_a_shown_link_and_a_later_one_is_called_new(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    dialog = invite(page, live_server, ui_world, width)
    dialog.get_by_role("button", name="Create link", exact=True).click()
    link = dialog.get_by_role("textbox", name="Link", exact=True)
    expect(link).to_be_visible(timeout=ANSWER)
    dialog.get_by_role("button", name="Close", exact=True).click()
    expect(dialog).to_have_count(0)
    again = page.get_by_role("button", name="Create new invitation link", exact=True)
    expect(again).to_be_visible()
    again.click()
    later = page.get_by_role("dialog", name="New invitation link", exact=True)
    expect(later).to_be_visible()
    page.keyboard.press("Escape")
    expect(later).to_have_count(0)
    expect(again).to_be_focused()
    expect(page.get_by_role("button", name=re.compile("Send invitation"))).to_have_count(0)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_install_token_is_selected_and_stays_until_done(
    page: Any, live_server: Any, ui_world: Any, width: int
) -> None:
    page.add_init_script(CLIPBOARD["missing"])
    visit(page, live_server, ui_world["users"]["administrator"], "/hosts?view=card", width)
    page.get_by_role("button", name="New", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add server")
    dialog.get_by_role("textbox", name="Name", exact=True).fill("salalah-1")
    dialog.get_by_role("button", name="Create", exact=True).click()
    install = page.locator("[data-install-token]")
    expect(install).to_be_visible(timeout=ANSWER)
    shown = page.get_by_role("dialog")
    shown.get_by_role("button", name="Copy token", exact=True).click()
    said = page.get_by_text(
        "Could not copy. The token is selected, copy it from there.", exact=True
    )
    expect(said.first).to_be_visible()
    assert install.evaluate("code => getSelection().toString() === code.textContent")
    page.mouse.click(4, 4)
    page.keyboard.press("Escape")
    page.go_back()
    page.wait_for_timeout(500)
    expect(install).to_be_visible(timeout=ANSWER)
    expect(page.get_by_role("dialog")).to_have_count(1)
    shown.get_by_role("button", name="Done", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
