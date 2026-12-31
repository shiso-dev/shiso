# ruff: noqa: E501 (the measures in the page are JavaScript)
"""Preferences has two tabs, General and Security. Every person sees and ends their own sessions
on the Security tab; Settings, Security keeps only the sign-out times."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from allauth.usersessions.models import UserSession
from django.conf import settings
from django.test import Client as WebClient
from playwright.sync_api import Locator, Page, Route, expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client
from base.tests.mfa_helpers import add_totp
from base.tests.outbox_helpers import committed

from .screen_rules import jumps
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page
from .ui_select import select_button

pytestmark = [pytest.mark.e2e, committed]

ROLES = ["administrator", "functional_consultant", "developer", "operations"]
SESSIONS = "**/api/v1/session/sessions"
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0"
SAFARI = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Version/17.0 Safari/604.1"
NEWER = datetime(2026, 12, 31, 9, 5, tzinfo=UTC)
OLDER = datetime(2026, 12, 30, 9, 5, tzinfo=UTC)
END_FIREFOX = "Sign out Firefox on Linux"


def person(world: dict[str, Any], role: str) -> User:
    if role in world["users"]:
        known: User = world["users"][role]
        return known
    user = User.objects.create(username=f"own-{role}")
    add_totp(user)
    Grant.objects.create(
        user=user, role=Role.objects.get(key=role), client=Client.objects.get(slug="u4a-acme")
    )
    return user


def elsewhere(user: User, agent: str, ip: str, seen: datetime) -> str:
    """A session the person left open in another browser; answers its key."""
    client = WebClient()
    client.force_login(user)
    key = client.session.session_key
    assert key
    UserSession.objects.update_or_create(
        session_key=key,
        defaults={"user": user, "user_agent": agent, "ip": ip, "last_seen_at": seen},
    )
    return key


def sign_in(page: Page, live_server: Any, user: User) -> None:
    """With two other sessions: Safari on an iPhone, and the older one, Firefox on Linux."""
    authenticate(page, live_server, user)
    elsewhere(user, SAFARI, "203.0.113.9", NEWER)
    elsewhere(user, FIREFOX, "198.51.100.7", OLDER)


def go(page: Page, live_server: Any, path: str, width: int = 1440) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server.url + path)
    settled(page)


def open_security(page: Page, live_server: Any, width: int = 1440) -> None:
    go(page, live_server, "/preferences#tab=security", width)
    expect(page.get_by_role("button", name=END_FIREFOX)).to_be_visible()


def strip(page: Page) -> Locator:
    """The tabs of Preferences (Settings has a strip of its own with a Security tab)."""
    return page.locator("main").get_by_role("tablist").filter(has_text="General")


def tab(page: Page, name: str) -> Locator:
    return strip(page).get_by_role("tab", name=name, exact=True)


def panel(page: Page) -> Locator:
    return page.locator("main").get_by_role("tabpanel")


def rows(page: Page) -> Locator:
    return page.get_by_role("region", name="Sessions list").locator("tbody tr")


def heading(page: Page, name: str) -> Locator:
    return page.locator("main").get_by_role("heading", name=name, exact=True)


@pytest.fixture
def admin(page: Page, live_server: Any, ui_world: dict[str, Any]) -> Iterator[Page]:
    sign_in(page, live_server, ui_world["users"]["administrator"])
    yield page


# --- who sees what ----------------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_every_role_finds_its_own_sessions_on_the_security_tab(page, live_server, ui_world, role):
    user = person(ui_world, role)
    sign_in(page, live_server, user)
    open_security(page, live_server)
    expect(heading(page, "Sessions")).to_be_visible()
    expect(rows(page)).to_have_count(3)


@pytest.mark.parametrize("role", ROLES[1:])
def test_settings_security_stays_closed_to_who_is_no_administrator(
    page, live_server, ui_world, role
):
    authenticate(page, live_server, person(ui_world, role))
    page.goto(f"{live_server.url}/security")
    expect(page.get_by_role("heading", name="Page not found").first).to_be_visible()


def test_settings_security_keeps_the_times_and_loses_the_list(admin, live_server):
    go(admin, live_server, "/security")
    expect(admin.get_by_label("Longest sign-in (hours)", exact=True)).to_be_visible()
    expect(heading(admin, "Sessions")).to_have_count(0)


# --- the tabs ---------------------------------------------------------------------------------


def test_general_is_open_and_holds_what_is_not_about_security(admin, live_server):
    go(admin, live_server, "/preferences")
    expect(tab(admin, "General")).to_have_attribute("aria-selected", "true")
    expect(strip(admin).get_by_role("tab")).to_have_text(["General", "Security"])
    expect(select_button(admin, "Appearance")).to_be_visible()
    expect(heading(admin, "Notifications")).to_be_visible()
    for name in ("Two-step sign-in", "Sessions", "Trusted browsers"):
        expect(heading(admin, name)).to_have_count(0)
    tab(admin, "Security").click()
    expect(heading(admin, "Sessions")).to_be_visible()
    names = panel(admin).get_by_role("heading").all_text_contents()
    assert names == ["Two-step sign-in", "Sessions", "Trusted browsers"]
    expect(select_button(admin, "Appearance")).to_have_count(0)


def test_a_tab_replaces_the_address_and_adds_no_step_to_back(admin, live_server):
    go(admin, live_server, "/attention")
    admin.get_by_role("button", name="Account menu").click()
    admin.get_by_role("menuitem", name="Preferences", exact=True).click()
    expect(tab(admin, "General")).to_have_attribute("aria-selected", "true")
    expect(admin).to_have_url(f"{live_server.url}/preferences")
    steps = admin.evaluate("history.length")
    tab(admin, "Security").click()
    expect(admin).to_have_url(f"{live_server.url}/preferences#tab=security")
    tab(admin, "General").click()
    expect(tab(admin, "General")).to_have_attribute("aria-selected", "true")
    expect(admin).not_to_have_url(re.compile("tab=security"))
    tab(admin, "Security").click()
    expect(admin).to_have_url(f"{live_server.url}/preferences#tab=security")
    assert admin.evaluate("history.length") == steps
    admin.go_back()
    expect(admin).to_have_url(f"{live_server.url}/attention")


def test_the_address_of_the_security_tab_opens_it(admin, live_server):
    open_security(admin, live_server)
    expect(tab(admin, "Security")).to_have_attribute("aria-selected", "true")


def test_the_keyboard_moves_in_the_tabs_goes_into_the_panel_and_signs_out(admin, live_server):
    go(admin, live_server, "/preferences")
    tab(admin, "General").focus()
    admin.keyboard.press("ArrowRight")
    expect(tab(admin, "Security")).to_be_focused()
    expect(tab(admin, "Security")).to_have_attribute("aria-selected", "true")
    expect(admin.get_by_role("button", name=END_FIREFOX)).to_be_visible()
    admin.keyboard.press("Tab")
    assert admin.evaluate("!!document.activeElement.closest('main [role=tabpanel]')")
    admin.get_by_role("button", name=END_FIREFOX).focus()
    admin.keyboard.press("Enter")
    expect(rows(admin)).to_have_count(2)


# --- the rows ---------------------------------------------------------------------------------

BADGE_JS = """e => { const s = getComputedStyle(e);
  return [s.borderTopLeftRadius, s.paddingTop, s.paddingLeft, s.fontSize, s.fontWeight]; }"""
# the badge around the words, and the gap between it and the text before it in the same cell
THIS_SESSION_JS = """row => {
  const cell = row.querySelector('td');
  const words = [...cell.querySelectorAll('span')].find(e => e.textContent.trim() === 'This session');
  let badge = words;
  while (badge !== cell && getComputedStyle(badge).backgroundColor === 'rgba(0, 0, 0, 0)') badge = badge.parentElement;
  if (badge === cell) return null;
  const walk = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
  let name = null;
  for (let node; (node = walk.nextNode()) && !badge.contains(node);) if (node.textContent.trim()) name = node;
  const range = document.createRange();
  range.setStart(name, 0);
  range.setEnd(name, name.textContent.trimEnd().length);
  return { gap: badge.getBoundingClientRect().left - range.getBoundingClientRect().right };
}"""


def test_a_row_names_browser_address_and_time_in_the_browsers_zone(admin, live_server):
    zone = admin.context.new_cdp_session(admin)
    zone.send("Emulation.setTimezoneOverride", {"timezoneId": "Asia/Karachi"})
    open_security(admin, live_server)
    table = admin.get_by_role("region", name="Sessions list")
    names = table.get_by_role("columnheader").all_text_contents()
    assert names[:4] == ["Browser", "IP address", "Signed in", "Last seen"]
    # newest first: this browser, then Safari, then Firefox
    expect(rows(admin).nth(1)).to_contain_text("Safari on iPhone")
    expect(rows(admin).nth(1)).to_contain_text("203.0.113.9")
    expect(rows(admin).nth(1)).to_contain_text("31 Dec 2026, 14:05")
    expect(rows(admin).nth(2)).to_contain_text("Firefox on Linux")
    expect(rows(admin).nth(2)).to_contain_text("30 Dec 2026, 14:05")


def test_this_session_is_a_badge_after_the_name_and_has_no_sign_out(admin, live_server):
    go(admin, live_server, "/access")
    of_a_list = admin.evaluate(
        f"""() => ({BADGE_JS})([...document.querySelectorAll('main tbody td span')].find(e =>
          e.querySelector(':scope > svg') && getComputedStyle(e).backgroundColor !== 'rgba(0, 0, 0, 0)'))"""
    )
    open_security(admin, live_server)
    here = rows(admin).first
    expect(here).to_contain_text("This session")
    expect(here.get_by_role("button")).to_have_count(0)
    expect(rows(admin).get_by_text("This session", exact=True)).to_have_count(1)
    found = here.evaluate(THIS_SESSION_JS)
    assert found, "This session has no badge around it"
    assert found["gap"] >= 4, found
    words = here.get_by_text("This session", exact=True)
    drawn = words.evaluate(
        "e => { while (getComputedStyle(e).backgroundColor === 'rgba(0, 0, 0, 0)') e = e.parentElement;"
        f" return ({BADGE_JS})(e); }}"
    )
    assert drawn == of_a_list


# --- signing a session out --------------------------------------------------------------------

# where the tabs, the headings above the list, the column headers and the rows that stay are drawn
STAYING_JS = """() => [...document.querySelectorAll('main [role=tab], main h2, main thead th, main tbody td')]
  .filter(e => !e.closest('tr')?.textContent.includes('Firefox')
    && !['Trusted browsers'].includes(e.textContent.trim())
    && !e.closest('[aria-label="Trusted browsers list"]'))
  .map(e => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width].map(Math.round); })"""


def test_sign_out_shows_that_it_works_says_so_and_moves_nothing_else(admin, live_server):
    held: list[Route] = []
    admin.route(f"{SESSIONS}/*", lambda route: held.append(route))
    open_security(admin, live_server)
    before = admin.evaluate(STAYING_JS)
    button = admin.get_by_role("button", name=END_FIREFOX)
    with admin.expect_request(f"{SESSIONS}/*"):
        button.click()
    expect(button).to_be_disabled()
    button.click(force=True)
    button.press("Enter")
    admin.wait_for_timeout(500)  # a second request would be on its way by now
    assert len(held) == 1
    held[0].continue_()
    told = admin.get_by_role("list", name="Notifications")
    expect(told.get_by_text("Firefox on Linux signed out.", exact=True)).to_be_visible()
    expect(rows(admin)).to_have_count(2)
    assert admin.evaluate(STAYING_JS) == before
    assert not UserSession.objects.filter(user_agent=FIREFOX).exists()


def test_a_sign_out_that_fails_keeps_the_row_and_says_what_happened(admin, live_server):
    admin.route(
        f"{SESSIONS}/*",
        lambda route: route.fulfill(status=500, json={"detail": "It did not work."}),
    )
    open_security(admin, live_server)
    admin.get_by_role("button", name=END_FIREFOX).click()
    expect(admin.get_by_role("dialog").or_(admin.get_by_role("alert")).first).to_be_visible()
    # by its markup: an open error dialog hides the page behind it from the roles
    kept = admin.locator('[aria-label="Sessions list"] tbody tr').filter(
        has_text="Firefox on Linux"
    )
    expect(kept).to_have_count(1)
    expect(admin.get_by_text("signed out")).to_have_count(0)


def test_the_ended_session_is_signed_out(page, live_server, ui_world):
    user = ui_world["users"]["developer"]
    authenticate(page, live_server, user)
    key = elsewhere(user, FIREFOX, "198.51.100.7", OLDER)
    open_security(page, live_server)
    page.get_by_role("button", name=END_FIREFOX).click()
    expect(rows(page)).to_have_count(1)
    other = WebClient()
    other.cookies[settings.SESSION_COOKIE_NAME] = key
    assert other.get("/api/v1/session/sessions").status_code in (401, 403)


# --- width, and nothing that moves ------------------------------------------------------------

# the right edge of the card that holds each of these
EDGES_JS = """names => names.map(name => {
  let e = [...document.querySelectorAll('main h2, main label, main dt')].find(x => x.textContent.trim() === name);
  while (getComputedStyle(e).boxShadow === 'none') e = e.parentElement;
  return [name, e.getBoundingClientRect().right];
})"""


def test_the_cards_end_where_the_header_ends(admin, live_server):
    address = f"/clients/{Client.objects.get(slug='u4a-acme').pk}?view=form"
    for width in (1800, 1440, 1280):
        go(admin, live_server, address, width)
        admin.locator('#record-buttons [data-action="edit"]').click()
        admin.get_by_role("button", name="Discard changes").wait_for()
        widest = admin.evaluate(
            """() => Math.max(...[...document.querySelectorAll('main article [data-grid=form] :is(input:not([type=checkbox], [type=radio]), select)')]
              .map(e => e.getBoundingClientRect().width))"""
        )
        go(admin, live_server, "/preferences", width)
        end = admin.locator("main [data-page-frame], [data-page-frame]").first
        right = end.evaluate("e => e.getBoundingClientRect().right")
        edges = admin.evaluate(EDGES_JS, ["Start page", "Notifications"])
        for name in ("Start page", "Appearance"):
            box = select_button(admin, name).bounding_box()
            assert box and box["width"] <= widest + 1, (width, name, box, widest)
        tab(admin, "Security").click()
        expect(admin.get_by_role("button", name=END_FIREFOX)).to_be_visible()
        edges += admin.evaluate(EDGES_JS, ["Two-step sign-in", "Sessions", "Trusted browsers"])
        assert all(abs(edge - right) < 0.5 for _, edge in edges), (width, right, edges)


@pytest.mark.parametrize("width", [1440, 375])
def test_changing_the_tab_moves_neither_the_strip_nor_the_header(admin, live_server, width):
    go(admin, live_server, "/preferences", width)
    expect(tab(admin, "Security")).to_be_visible()
    header = admin.locator("header")
    at = (header.bounding_box(), strip(admin).bounding_box())
    for name in ("Security", "General", "Security"):
        assert jumps(admin, tab(admin, name).click) == [], name
        assert (header.bounding_box(), strip(admin).bounding_box()) == at, name


def test_the_page_is_drawn_only_once_the_sessions_are_read(admin, live_server):
    held: list[Route] = []
    go(admin, live_server, "/attention")
    admin.route(SESSIONS, lambda route: held.append(route))
    admin.get_by_role("button", name="Account menu").click()
    with admin.expect_request(SESSIONS, timeout=10_000):
        admin.get_by_role("menuitem", name="Preferences", exact=True).click()
    admin.wait_for_timeout(1000)  # the other three reads are through long before
    expect(strip(admin)).to_have_count(0)
    held[0].continue_()
    expect(tab(admin, "General")).to_be_visible()
    tab(admin, "Security").click()
    # further reads of the list are still held, so the row comes from the one before the page
    expect(admin.get_by_role("button", name=END_FIREFOX)).to_be_visible()


# --- a phone ----------------------------------------------------------------------------------


def test_a_phone_stacks_the_rows_with_their_words_and_large_targets(admin, live_server):
    go(admin, live_server, "/preferences", 375)
    fits = "document.documentElement.scrollWidth <= 375"
    assert admin.evaluate(fits)
    tab(admin, "Security").click()
    firefox = rows(admin).filter(has_text="Firefox on Linux")
    for word in ("Browser", "IP address", "Signed in", "Last seen"):
        expect(firefox.get_by_text(word, exact=True)).to_be_visible()
    assert admin.evaluate(fits)
    targets = strip(admin).get_by_role("tab").all()
    targets += [
        one
        for role in ("button", "link")
        for one in panel(admin).get_by_role(role).all()
        if not (one.get_attribute("aria-label") or "").startswith("Help")
    ]
    for label in ("Safari on iPhone", "Firefox on Linux"):
        expect(panel(admin).get_by_role("button", name=f"Sign out {label}")).to_be_visible()
    for target in targets:
        box = target.bounding_box()
        assert box and box["height"] >= 44, (target.text_content(), box)
