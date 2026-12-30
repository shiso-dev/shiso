"""A focused button keeps its ring while a record is saved, and the answer to a save is shown at
once: no wait for the record to be read again."""

import time
from collections.abc import Callable
from typing import Any

import pytest
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_envlists_e2e import open_beside_the_side_list
from .test_envlists_repair_e2e import EDIT, SLOW, press, sign_in
from .test_focusback_e2e import RECORD, client_page, crumb, hold, reached, start_save, writes
from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]
HELD = 5.0  # seconds the record's read is held back


def button(page: Any, name: str) -> Any:
    return page.get_by_role("button", name=name, exact=True)


def answer(page: Any, held: list[Any]) -> None:
    """Lets the held save through and returns once the browser has its answer."""
    with page.expect_response(lambda r: r.request.method == "PATCH"):
        held[0].continue_()


def timed(page: Any, reads: list[Any], done: Callable[[], bool]) -> float:
    """Seconds until `done`; the held reads go through after HELD."""
    start = time.monotonic()
    while True:
        spent = time.monotonic() - start
        if spent > HELD:
            while reads:
                reads.pop(0).continue_()
        if done():
            return spent
        assert spent < SLOW / 1000, "never"
        page.wait_for_timeout(50)


def test_the_ring_stays_on_save_and_discard_during_a_save(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    press(page, page.get_by_role("button", **EDIT))
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed")
    save, discard = button(page, "Save changes"), button(page, "Discard changes")
    ring = page.evaluate("""() => {
      const probe = document.body.appendChild(document.createElement('i'));
      probe.style.boxShadow = '0 0 0 var(--ring-width) var(--ring)';
      const ring = getComputedStyle(probe).boxShadow;
      probe.remove();
      return ring;
    }""")
    save.focus()
    held = hold(page, RECORD.format(lone.pk), "PATCH")
    page.keyboard.press("Enter")
    reached(page, held)
    expect(save).to_have_attribute("aria-disabled", "true")
    expect(save).to_be_focused()
    page.wait_for_timeout(600)  # the ring is eased in
    expect(save).to_have_css("box-shadow", ring)
    page.keyboard.press("Tab")
    expect(discard).to_be_focused()
    expect(discard).to_have_css("box-shadow", ring)
    held[0].continue_()


def test_the_arrow_in_the_search_box_has_one_ring(page, live_server, world):  # noqa: F811
    client_page(page, live_server)
    press(page, crumb(page))
    arrow = button(page, "Search options")
    expect(arrow).to_be_visible(timeout=SLOW)
    page.locator("main").get_by_role("combobox").first.click()
    page.keyboard.press("Tab")
    expect(arrow).to_be_focused()
    page.wait_for_timeout(600)  # the ring is eased in
    assert arrow.evaluate("e => getComputedStyle(e).boxShadow") == "none"
    assert "inset" in arrow.evaluate("e => getComputedStyle(e, '::before').boxShadow")


def test_a_click_during_the_save_leaves_on_the_answer(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    sent = writes(page)
    held = start_save(page, lone)
    reads = hold(page, RECORD.format(lone.pk) + "*", "GET")
    press(page, crumb(page))
    page.wait_for_timeout(300)
    answer(page, held)
    spent = timed(page, reads, lambda: page.url == live_server.url + "/clients")
    print(f"rule 2: left {spent:.2f} s after the answer")
    assert spent < 1, spent
    page.unroute(RECORD.format(lone.pk) + "*")
    for read in reads:
        read.continue_()
    press(page, page.get_by_role("link", name="Renamed", exact=True))
    expect(page.get_by_role("heading", name="Renamed", level=1)).to_be_visible(timeout=SLOW)
    assert sent == ["PATCH"], sent


def release(page: Any, lists: list[Any]) -> None:
    """Lets the side list's read land and be drawn: what is asserted next is after it."""
    reached(page, lists)
    with page.expect_response(lambda r: "page_size=100" in r.url and r.request.method == "GET"):
        for read in lists:
            read.continue_()
        page.unroute_all()
    page.wait_for_timeout(500)


def shown_at_once(page: Any, url: str, old: str, what: str) -> None:
    """The record on screen is renamed and saved with its next read held back."""
    press(page, page.get_by_role("button", **EDIT))
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed")
    held = hold(page, url, "PATCH")
    press(page, button(page, "Save changes"))
    reached(page, held)
    reads = hold(page, url + "*", "GET")
    answer(page, held)
    trail = page.get_by_role("navigation", name="Breadcrumb")
    heading = page.get_by_role("heading", name="Renamed", level=1)

    def shown() -> bool:
        return (
            heading.is_visible()
            and page.get_by_role("button", **EDIT).is_visible()
            and "Renamed" in trail.inner_text()
            and old not in trail.inner_text()
        )

    spent = timed(page, reads, shown)
    print(f"rule 3 ({what}): name and Edit {spent:.2f} s after the answer")
    assert spent < 1, spent
    expect(page.get_by_role("button", **EDIT)).to_be_focused()
    page.unroute(url + "*")
    for read in reads:
        read.continue_()


def read_through(page: Any, tabs: list[str]) -> None:
    page.wait_for_load_state("networkidle")
    expect(page.locator("main [role=tab]")).to_have_text(tabs, timeout=SLOW)
    expect(page.get_by_role("heading", name="Renamed", level=1)).to_be_visible()


def test_a_client_shows_the_answer_at_once(page, live_server, world):  # noqa: F811
    lone = client_page(page, live_server)
    tabs = page.locator("main [role=tab]").all_inner_texts()
    shown_at_once(page, RECORD.format(lone.pk), "Lone", "client")
    read_through(page, tabs)


def test_an_environment_beside_the_side_list_too(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    make_incident(environment=env)
    old = env.name
    authenticate(page, live_server, make_admin("rest-admin"))
    open_beside_the_side_list(page, live_server, env, (1440, 700))
    expect(page.get_by_role("heading", name=old, level=1)).to_be_visible(timeout=SLOW)
    warning = page.locator("main p[data-tone]")
    expect(warning).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    said, tabs = warning.inner_text(), page.locator("main [role=tab]").all_inner_texts()
    shown_at_once(page, f"**/api/v1/models/*.environment/{env.pk}", old, "environment")
    expect(warning).to_have_text(said, use_inner_text=True)
    read_through(page, tabs)
    expect(warning).to_have_text(said, use_inner_text=True)


@pytest.mark.parametrize("meanwhile", [False, True])
@pytest.mark.parametrize("of", ["clients", "projects"])
def test_after_a_new_record_the_focus_is_on_edit(page, live_server, world, of, meanwhile):  # noqa: F811
    path = "/clients/new" if of == "clients" else f"/projects/new?client={world.a.pk}"
    sign_in(page, live_server, path, (1440, 700))
    page.get_by_role("textbox", name="Name", exact=True).fill("Fresh", timeout=SLOW)
    short = page.get_by_role("textbox", name="Short name", exact=True)
    if short.count():
        short.fill("fresh")
    page.wait_for_load_state("networkidle")
    held = hold(page, "**/api/v1/models/*/", "POST")
    press(page, button(page, "Save changes"))
    reached(page, held)
    if meanwhile:
        menu = page.locator("header button[aria-haspopup]").first
        press(page, menu)
        expect(page.get_by_role("menu")).to_be_visible()
    held[0].continue_()
    edit = page.get_by_role("button", **EDIT)
    expect(edit).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)  # what takes the focus late
    if meanwhile:  # the new page closes the menu: Edit still does not take the focus
        expect(edit).not_to_be_focused()
    else:
        expect(edit).to_be_focused()


def test_what_is_typed_before_the_read_lands_stays(page, live_server, world):  # noqa: F811
    # a new record's page waits for its first read, so only a saved one can be edited that early
    lone = client_page(page, live_server)
    press(page, page.get_by_role("button", **EDIT))
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed")
    reads = hold(page, RECORD.format(lone.pk) + "*", "GET")
    press(page, button(page, "Save changes"))
    press(page, page.get_by_role("button", **EDIT))
    street = page.get_by_role("textbox", name="Street", exact=True)
    street.fill("Typed early", timeout=SLOW)
    reached(page, reads)
    for read in reads:
        read.continue_()
    page.unroute_all()
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(1000)
    expect(street).to_have_value("Typed early")


def test_the_side_list_says_the_new_name_at_once(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    authenticate(page, live_server, make_admin("rest-admin"))
    open_beside_the_side_list(page, live_server, env, (1440, 700))
    expect(page.get_by_role("heading", name=env.name, level=1)).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    row = page.locator(f'main a[href*="child={env.pk}"][aria-current]')
    expect(row).to_contain_text(env.name)
    press(page, page.get_by_role("button", **EDIT))
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed")
    url = f"**/api/v1/models/*.environment/{env.pk}"
    held = hold(page, url, "PATCH")
    press(page, button(page, "Save changes"))
    reached(page, held)
    lists = hold(page, "**/api/v1/models/*.environment/?*", "GET")
    answer(page, held)
    spent = timed(page, lists, lambda: "Renamed" in row.inner_text())
    print(f"rule 1: marked row {spent:.2f} s after the answer")
    assert spent < 1, spent
    release(page, lists)
    expect(row).to_contain_text("Renamed")


def test_record_created_comes_with_the_new_page(page, live_server, world):  # noqa: F811
    sign_in(page, live_server, "/clients/new", (1440, 700))
    page.get_by_role("textbox", name="Name", exact=True).fill("Fresh", timeout=SLOW)
    page.get_by_role("textbox", name="Short name", exact=True).fill("fresh")
    page.wait_for_load_state("networkidle")
    reads = hold(page, "**/api/v1/models/tenancy.client/*", "GET")
    save, said = button(page, "Save changes"), page.get_by_text("Record created.").first
    with page.expect_response(lambda r: r.request.method == "POST"):
        press(page, save)
    reached(page, reads)
    page.wait_for_timeout(1000)
    expect(said).to_be_hidden()
    expect(save).to_have_attribute("aria-disabled", "true")
    for read in reads:
        read.continue_()
    page.unroute_all()
    expect(said).to_be_visible(timeout=SLOW)
    expect(page.get_by_role("heading", name="Fresh", level=1)).to_be_visible(timeout=1000)
    expect(save).to_have_count(0, timeout=1000)


def test_a_new_type_moves_the_row_at_once(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    authenticate(page, live_server, make_admin("rest-admin"))
    open_beside_the_side_list(page, live_server, env, (1440, 700))
    expect(page.get_by_role("heading", name=env.name, level=1)).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    pane = page.get_by_role("complementary", name="Workspace items")
    rows = pane.locator(f'a[href*="child={env.pk}"]')
    under = pane.locator("details").filter(has=page.locator("summary", has_text="Development"))
    press(page, page.get_by_role("button", **EDIT))
    choose(page, "Environment type", "Development")
    url = f"**/api/v1/models/*.environment/{env.pk}"
    held = hold(page, url, "PATCH")
    press(page, button(page, "Save changes"))
    reached(page, held)
    lists = hold(page, "**/api/v1/models/*.environment/?*", "GET")
    answer(page, held)
    said = page.get_by_text("Changes saved.").first
    timed(page, lists, lambda: said.is_visible())
    # the list's read is still held (3 s is well inside HELD)
    expect(under.locator(f'a[href*="child={env.pk}"]')).to_have_count(1, timeout=3000)
    expect(rows).to_have_count(1)
    release(page, lists)
    expect(under.locator(f'a[href*="child={env.pk}"]')).to_have_count(1)
    expect(rows).to_have_count(1)
