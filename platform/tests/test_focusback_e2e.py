"""After a window or a Save the focus is where the person was, and a click made while a record is
being saved is not lost."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Client
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.outbox_helpers import committed

from .test_envlists_repair_e2e import EDIT, SLOW, lengthen, press, scroll, sign_in
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
GEAR = {"name": "Record actions", "exact": True}
RECORD = "**/api/v1/models/tenancy.client/{}"


def client_page(page: Any, live_server: Any, quiet: bool = True) -> Client:
    lone = Client.objects.create(name="Lone", slug="lone")  # no projects: Delete is allowed
    sign_in(page, live_server, f"/clients/{lone.pk}", (1440, 700))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    if quiet:
        page.wait_for_load_state("networkidle")
    return lone


def hold(page: Any, url: str, method: str = "") -> list[Any]:
    """Requests wait here until the test lets them go: `held[0].continue_()`."""
    held: list[Any] = []
    page.route(
        url,
        lambda r: held.append(r) if method in ("", r.request.method) else r.continue_(),
    )
    return held


def reached(page: Any, held: list[Any]) -> None:
    for _ in range(SLOW // 50):
        if held:
            return
        page.wait_for_timeout(50)
    raise AssertionError("the request never came")


def open_window(page: Any, entry: str, keyboard: bool) -> None:
    gear = page.get_by_role("button", **GEAR)
    item = page.get_by_role("menuitem", name=entry)
    if keyboard:
        gear.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("menuitem").first).to_be_focused(timeout=SLOW)
        item.focus()
        page.keyboard.press("Enter")
    else:
        press(page, gear)
        press(page, item)


def close_window(page: Any, how: str) -> None:
    window = page.get_by_role("dialog")
    expect(window.get_by_role("button", name="Close")).to_be_visible(timeout=SLOW)
    if how == "Escape":
        page.keyboard.press("Escape")
    else:
        press(page, window.get_by_role("button", name=how, exact=True))


def back_on_the_gear(page: Any, what: object, saving: bool = False) -> None:
    expect(page.get_by_role("dialog")).to_have_count(0, timeout=SLOW)
    if not saving:  # `settled` waits for the form, which is busy until the save is through
        settled(page)
    page.wait_for_timeout(300)  # what takes the focus late
    where = page.evaluate("document.activeElement.outerHTML.slice(0, 120)")
    assert page.get_by_role("button", **GEAR).evaluate("e => e === document.activeElement"), (
        what,
        where,
    )


def test_a_window_from_the_menu_gives_the_focus_back(page, live_server, world):  # noqa: F811
    client_page(page, live_server)
    for turn in range(10):
        how, keyboard = ("Escape", "Cancel", "Close")[turn % 3], turn % 2 == 1
        open_window(page, "Delete", keyboard)
        close_window(page, how)
        back_on_the_gear(page, (turn, how, keyboard))


@pytest.mark.parametrize("entry,code", [("Delete", "Confirm"), ("Clear history", "History")])
@pytest.mark.parametrize("keyboard", [False, True])
def test_also_when_the_window_comes_late(page, live_server, world, entry, code, keyboard):  # noqa: F811
    # the confirmation's code also comes with the history, so it is held from before the page
    held = hold(page, f"**/{code}Dialog*.js")
    client_page(page, live_server, quiet=False)
    page.wait_for_timeout(1500)  # the page's other parts
    open_window(page, entry, keyboard)
    reached(page, held)
    page.wait_for_timeout(1000)
    held[0].continue_()
    close_window(page, "Escape")
    back_on_the_gear(page, (entry, keyboard))


def test_another_window_gives_it_back_too(page, live_server, world):  # noqa: F811
    client_page(page, live_server)
    for turn, how in enumerate(("Escape", "Cancel", "Close", "Escape")):
        open_window(page, "Clear history", turn % 2 == 1)
        close_window(page, how)
        back_on_the_gear(page, (turn, how))


def test_the_buttons_stay_where_they_are_when_the_count_arrives(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    held = hold(page, f"**/{lone.pk}/messages/?page_size=1")
    open_window(page, "Clear history", False)
    reached(page, held)
    window = page.get_by_role("dialog")
    expect(window.get_by_text("Counting the entries")).to_be_visible(timeout=SLOW)
    page.wait_for_timeout(600)  # the window has come in
    buttons = [window.get_by_role("button", name=n, exact=True) for n in ("Cancel", "Close")]
    before = [button.bounding_box() for button in buttons]
    held[0].continue_()
    expect(window.get_by_text("deleted for good")).to_be_visible(timeout=SLOW)
    assert [button.bounding_box() for button in buttons] == before


def start_save(page: Any, lone: Client, name: str = "Renamed", at: int = 0) -> list[Any]:
    press(page, page.get_by_role("button", **EDIT))
    page.get_by_role("textbox", name="Name", exact=True).fill(name)
    if at:
        assert scroll(page, at) == at
    held = hold(page, RECORD.format(lone.pk), "PATCH")
    press(page, page.get_by_role("button", name="Save"))
    reached(page, held)
    return held


def saved(page: Any, held: list[Any]) -> None:
    held[0].continue_()
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)


@pytest.mark.parametrize("closed", ["before", "after"])
def test_save_and_at_once_delete_and_escape(page, live_server, world, closed):  # noqa: F811
    lone = client_page(page, live_server)
    held = start_save(page, lone)
    open_window(page, "Delete", False)
    if closed == "before":
        close_window(page, "Escape")
        back_on_the_gear(page, "during the save", saving=True)
        saved(page, held)
    else:
        expect(page.get_by_role("dialog")).to_be_visible(timeout=SLOW)
        held[0].continue_()
        page.wait_for_timeout(2000)
        close_window(page, "Escape")
    back_on_the_gear(page, closed)


def focus_is(page: Any) -> Any:
    return page.evaluate("""() => {
      const e = document.activeElement;
      return {name: e.getAttribute('aria-label') || e.textContent.trim().slice(0, 40),
        tag: e.tagName,
        top: Boolean(e.closest('[data-page-frame]')), y: window.scrollY};
    }""")


def test_the_focus_stays_on_save_until_the_answer(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    lengthen(page)
    held = start_save(page, lone, at=300)
    reads = hold(page, RECORD.format(lone.pk) + "*", "GET")
    assert focus_is(page)["name"] == "Save changes", focus_is(page)
    held[0].continue_()
    reached(page, reads)  # saved, the record is being read again
    expect(page.get_by_role("button", **EDIT)).to_be_focused()
    now = focus_is(page)
    assert now["name"] == "Edit" and abs(now["y"] - 300) <= 2, now
    page.keyboard.press("Tab")
    now = focus_is(page)
    assert now["top"] and now["tag"] != "BODY" and abs(now["y"] - 300) <= 2, now
    for read in reads:
        read.continue_()


def crumb(page: Any, name: str = "Clients") -> Any:
    return page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name=name, exact=True
    )


def writes(page: Any) -> list[Any]:
    seen: list[Any] = []
    page.on(
        "request",
        lambda r: seen.append(r.method) if r.method in ("PATCH", "POST") and "/models/" in r.url
        else None,
    )  # fmt: skip
    return seen


def test_a_click_during_the_save_goes_there_after_it(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    sent = writes(page)
    held = start_save(page, lone)
    press(page, crumb(page))
    page.wait_for_timeout(300)
    held[0].continue_()
    expect(page).to_have_url(live_server.url + "/clients", timeout=SLOW)
    expect(page.get_by_role("link", name="Renamed", exact=True)).to_be_visible(timeout=SLOW)
    assert sent == ["PATCH"], sent


def test_a_refused_save_keeps_the_record(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    held = start_save(page, lone, name="")
    press(page, crumb(page))
    page.wait_for_timeout(300)
    held[0].continue_()
    name = page.get_by_role("textbox", name="Name", exact=True)
    expect(name).to_have_attribute("aria-invalid", "true", timeout=SLOW)
    expect(page.get_by_text("This field may not be blank.").first).to_be_visible()
    page.wait_for_timeout(500)
    expect(name).to_be_focused()
    expect(page).to_have_url(f"{live_server.url}/clients/{lone.pk}")


def test_of_two_clicks_the_last_one_counts(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    held = start_save(page, lone)
    press(page, crumb(page))
    page.wait_for_timeout(300)
    press(page, page.locator("header a[href='/home']").first)
    page.wait_for_timeout(300)
    held[0].continue_()
    expect(page).to_have_url(live_server.url + "/home", timeout=SLOW)
    page.wait_for_timeout(500)
    expect(page).to_have_url(live_server.url + "/home")
    page.go_back()
    expect(page).to_have_url(f"{live_server.url}/clients/{lone.pk}", timeout=SLOW)


def test_a_click_while_a_new_record_is_saved_wins(page, live_server, world):  # noqa: F811
    sign_in(page, live_server, "/clients/new", (1440, 700))
    name = page.get_by_role("textbox", name="Name", exact=True)
    name.fill("Fresh", timeout=SLOW)
    page.get_by_role("textbox", name="Short name", exact=True).fill("fresh")
    held = hold(page, "**/api/v1/models/tenancy.client/", "POST")
    press(page, page.get_by_role("button", name="Save"))
    reached(page, held)
    press(page, page.locator("header a[href='/home']").first)
    page.wait_for_timeout(300)
    held[0].continue_()
    expect(page).to_have_url(live_server.url + "/home", timeout=SLOW)
    page.wait_for_timeout(1000)
    expect(page).to_have_url(live_server.url + "/home")
    assert Client.objects.filter(slug="fresh").count() == 1
