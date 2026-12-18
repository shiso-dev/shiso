# ruff: noqa: E501  (the page scripts are one JavaScript line per statement)
"""U5r2b1 in the built browser app: part 0, page transitions, swipe to
dismiss, safe triangles, and a mutation proof for the status and label gates."""

import re

import pytest
from playwright.sync_api import Dialog, Page, expect

from base.tenancy.models import Environment
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5c3a_e2e import found as found
from .test_u5r2a_e2e import BOTH, failures_of, inject, look, theme_of
from .test_web_e2e import ROOT, sign_out
from .test_web_e2e import page as page
from .ui_gates_r2a import LABEL_COLOUR_JS, STATUS_ICON_JS
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = ROOT / ".tmp/u5r2b1"


def snap(page: Page, name: str, scheme: str, width: int) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{scheme}-{width}.png"), full_page=True)


# --- part 0 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("scheme,width", BOTH)
def test_project_cards_show_environment_counts_with_status_icons(
    page, live_server, ui_world, scheme, width
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, scheme, width)
    page.goto(live_server.url + "/projects?view=card")
    settled(page)
    groups = page.locator("main ul[class*=cards] [data-status]")
    assert groups.count() >= 1
    assert page.locator("main ul[class*=cards] [data-status] svg").count() >= groups.count()
    assert failures_of(page, STATUS_ICON_JS) == []
    snap(page, "project-cards", scheme, width)


def test_the_status_icon_gate_fails_on_a_bare_dot(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/projects?view=card")
    settled(page)
    assert failures_of(page, STATUS_ICON_JS) == []
    page.evaluate(
        "() => document.querySelectorAll('main ul[class*=cards] [data-status] svg').forEach(s => s.remove())"
    )
    assert any(x.startswith("status:") for x in failures_of(page, STATUS_ICON_JS))


def test_theme_button_round_trip_through_sign_out_and_preferences(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    page.goto(live_server.url + "/clients")
    settled(page)
    page.get_by_role("button", name="Theme", exact=True).click()
    page.get_by_role("menuitem", name="Dark", exact=True).click()
    expect(page.get_by_text("Preferences saved.").first).to_be_visible()
    assert theme_of(page) == "dark"
    sign_out(page)
    assert theme_of(page) == "dark"  # the sign-in page reads the shiso_theme cookie
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/preferences")
    settled(page)
    expect(page.locator("#theme")).to_contain_text("Dark")
    choose(page, "Appearance", "Light")  # the Preferences path and the menu share one save
    page.goto(live_server.url + "/clients")
    settled(page)
    page.get_by_role("button", name="Theme", exact=True).click()
    expect(page.get_by_role("menuitem", name="Light", exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    snap(page, "theme-menu", "light", 1280)


# --- owner decision, 9 November: field labels are the text colour ------------------------------


@pytest.mark.parametrize("scheme,width", BOTH)
def test_optional_field_labels_use_the_text_colour(page, live_server, ui_world, scheme, width):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, scheme, width)
    page.goto(live_server.url + "/environments/new")
    settled(page)
    assert page.locator("main dl[class*=kv] > dt").count() >= 2
    assert failures_of(page, LABEL_COLOUR_JS) == []


def test_the_label_colour_gate_fails_on_a_muted_label(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/environments/new")
    settled(page)
    assert failures_of(page, LABEL_COLOUR_JS) == []
    inject(page, "main dl[class*=kv] > dt { color: var(--text-muted) !important; }")
    assert any(x.startswith("label colour:") for x in failures_of(page, LABEL_COLOUR_JS))


# --- feature 9: page transitions follow decision 0131 -------------------------------------------

COUNT_TRANSITIONS = """() => {
  window.__fades = 0;
  const start = document.startViewTransition;
  if (!start) return;
  document.startViewTransition = function (...args) { window.__fades += 1; return start.apply(this, args); };
}"""


def fades(page: Page) -> int:
    return int(page.evaluate("window.__fades"))


def open_list(page: Page, live_server, route: str = "/clients?view=list") -> None:
    page.goto(live_server.url + route)
    settled(page)
    page.evaluate(COUNT_TRANSITIONS)  # counted from here: the page's own load is not a navigation


def test_a_pointer_drill_in_fades_and_keyboard_pager_breadcrumb_and_back_do_not(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    open_list(page, live_server)
    page.get_by_role("link", name="Acme Trading").first.click()  # a mouse click
    page.wait_for_url("**/clients/*")
    settled(page)
    assert fades(page) == 1
    page.get_by_role("button", name="Next record").click()  # record paging stays instant
    page.wait_for_url("**/clients/*")
    settled(page)
    assert fades(page) == 1
    page.go_back()  # history traversal stays instant
    settled(page)
    assert fades(page) == 1
    page.get_by_role("navigation", name="Breadcrumb").get_by_role("link").first.click()
    page.wait_for_url("**/clients*")
    settled(page)
    assert fades(page) == 1, "a breadcrumb click must stay instant"
    page.get_by_role("link", name="Acme Trading").first.focus()
    page.keyboard.press("Enter")  # keyboard drill-in stays instant
    page.wait_for_url("**/clients/*")
    settled(page)
    assert fades(page) == 1, "Enter on a row must stay instant"


def test_reduced_motion_never_fades(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    page.emulate_media(reduced_motion="reduce")
    open_list(page, live_server)
    page.get_by_role("link", name="Acme Trading").first.click()
    page.wait_for_url("**/clients/*")
    settled(page)
    assert fades(page) == 0


# --- feature 10: swipe to dismiss ------------------------------------------------------------------

SWIPE = """(el, [dx, dy]) => {
  const r = el.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const fire = (target, type, ox, oy) => target.dispatchEvent(new PointerEvent(type, {
    bubbles: true, cancelable: true, pointerType: 'touch', pointerId: 7, isPrimary: true,
    button: 0, buttons: type === 'pointerup' ? 0 : 1, clientX: x + ox, clientY: y + oy }));
  fire(el, 'pointerdown', 0, 0);
  for (let i = 1; i <= 6; i++) fire(window, 'pointermove', dx * i / 6, dy * i / 6);
  fire(window, 'pointerup', dx, dy);
}"""


def swipe(locator, dx: int = 0, dy: int = 0) -> None:
    locator.evaluate(SWIPE, [dx, dy])


def show_toast(page: Page) -> None:
    page.get_by_role("button", name="Theme", exact=True).click()
    page.get_by_role("menuitem", name="Light", exact=True).click()
    expect(page.get_by_text("Preferences saved.").first).to_be_visible()


def test_a_toast_follows_the_finger_and_goes_when_swiped(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    page.goto(live_server.url + "/clients")
    settled(page)
    show_toast(page)
    toast = page.locator("li", has_text="Preferences saved.")
    swipe(toast, dx=6)  # under the threshold: it springs back
    page.wait_for_timeout(400)
    expect(toast).to_be_visible()
    assert page.evaluate("el => el.style.transform", toast.element_handle()) in ("", "none")
    swipe(toast, dx=240)
    expect(toast).to_have_count(0)


def test_a_dialog_swipes_down_on_a_phone_and_a_dirty_one_asks_first(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 375)
    page.goto(live_server.url + "/hosts")
    settled(page)
    page.get_by_role("button", name="Add server", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add server")
    dialog.wait_for()
    header = dialog.get_by_role("heading").first
    swipe(header, dy=400)  # clean: closes
    expect(dialog).to_have_count(0)
    page.get_by_role("button", name="Add server", exact=True).click()
    dialog.wait_for()
    dialog.get_by_role("textbox").first.fill("unsaved work")
    asked: list[str] = []

    def refuse(d: Dialog) -> None:
        asked.append(d.message)
        d.dismiss()

    page.once("dialog", refuse)
    swipe(header, dy=400)
    page.wait_for_timeout(500)
    assert asked == ["Discard your unsaved changes?"], "the same guard as Escape and Cancel"
    expect(dialog).to_be_visible()
    page.once("dialog", lambda d: d.accept())
    swipe(header, dy=400)
    expect(dialog).to_have_count(0)


def test_a_delete_confirmation_cannot_be_swiped_away(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 375)
    prod = ui_world["prod"]
    spare = Environment.objects.create(
        project=prod.project, client=prod.client, name="Acme ERP / Spare", kind="development"
    )
    page.goto(live_server.url + f"/environments/{spare.pk}")
    settled(page)
    page.get_by_role("button", name=re.compile("Actions|More actions|Record actions")).first.click()
    page.get_by_role("menuitem", name=re.compile("^Delete")).first.click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    swipe(dialog.get_by_role("heading").first, dy=400)
    page.wait_for_timeout(500)
    expect(dialog).to_be_visible()


# --- feature 18: safe triangle ---------------------------------------------------------------------


def test_a_diagonal_path_to_the_submenu_keeps_it_open(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    page.goto(live_server.url + "/design/components")
    settled(page)
    page.get_by_role("button", name="Open menu").click()
    parent = page.get_by_role("menuitem", name="More options")
    parent.hover()
    target = page.get_by_role("menuitem", name="Sub item two")
    target.wait_for()
    start = parent.bounding_box()
    end = target.bounding_box()
    assert start and end
    x0, y0 = start["x"] + 14, start["y"] + start["height"] / 2
    x1, y1 = end["x"] + 12, end["y"] + end["height"] / 2
    # a straight diagonal from the trigger down-right to the sub item, over the items beneath it
    page.mouse.move(x0, y0)
    for i in range(1, 25):
        page.mouse.move(x0 + (x1 - x0) * i / 24, y0 + (y1 - y0) * i / 24)
        page.wait_for_timeout(15)
    expect(target).to_be_visible()
    page.mouse.move(x1, y1)
    page.mouse.click(x1, y1)
