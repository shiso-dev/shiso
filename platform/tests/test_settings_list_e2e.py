"""Settings in a real browser: the names of its pages stand in a list on the left, as in Odoo; in a
window below 1200 px a button opens them."""

import re
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from base.accounts.models import User
from base.configuration.models import Setting
from base.tests.outbox_helpers import committed
from base.view_engine import menu
from base.view_engine.menu import Group, Item

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

LONG = "Settings of an add-on with a very long name"


def names(page: Page) -> Locator:
    return page.get_by_role("tablist", name="Settings", exact=True)


def tab(page: Page, name: str) -> Locator:
    return names(page).get_by_role("tab", name=name, exact=True)


def button(page: Page) -> Locator:
    return page.get_by_role("button", name="Settings pages", exact=True)


def in_the_menu(page: Page, live_server: Any) -> dict[str, str]:
    """Each Settings page the person may open and its icon, in the menu's order."""
    tree = page.request.get(f"{live_server.url}/api/v1/navigation?version=2").json()
    (settings,) = (app for app in tree["apps"] if app["key"] == "base.menu_settings")
    return {item["label"]: item.get("icon", "package") for item in settings["items"]}


def go(page: Page, live_server: Any, path: str) -> None:
    page.goto(live_server.url + path)
    settled(page)


@pytest.fixture
def admin(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])


@pytest.fixture
def four_more(monkeypatch):
    """Four more pages, as add-ons bring them: one with a long name, none with an icon."""
    declared = menu.declared_groups
    more = tuple(
        Item(f"more.{i}", name, f"/more-{i}", tag="security", groups="administrator")
        for i, name in enumerate((LONG, "Print layouts", "Backup destinations", "Webhooks"))
    )
    monkeypatch.setattr(
        menu,
        "declared_groups",
        lambda: [*declared(), Group("base.menu_settings", "Settings", more, 105)],
    )


def test_every_name_stands_in_the_list_with_its_icon(page, live_server, admin):
    go(page, live_server, "/access")
    tabs = names(page).get_by_role("tab")
    icons = in_the_menu(page, live_server)
    expect(names(page).locator("[role=tab] [title]")).to_have_text(list(icons))
    for name in icons:  # a heading above a name is no part of it
        expect(tab(page, name)).to_be_visible()
    expect(names(page)).to_have_attribute("aria-orientation", "vertical")
    drawn = tabs.evaluate_all("tabs => tabs.map(t => t.querySelector('svg').getAttribute('class'))")
    for icon, classes in zip(icons.values(), drawn, strict=True):
        assert f"lucide-{icon}" in classes.split()
    for each in tabs.all():
        expect(each).to_be_in_viewport(ratio=1)
    # one below the other, left of the page
    lefts = tabs.evaluate_all("tabs => tabs.map(t => t.getBoundingClientRect().left)")
    assert len(set(lefts)) == 1
    box, sheet = names(page).bounding_box(), page.get_by_role("tabpanel").bounding_box()
    assert box and sheet and box["x"] + box["width"] < sheet["x"]
    expect(names(page).get_by_role("tab", selected=True)).to_have_text(["People and access"])
    expect(names(page).get_by_text("Alerts", exact=True)).to_be_visible()
    # the page has its own name, once, and the app's name stands in the header alone
    expect(page.get_by_role("heading", level=1)).to_have_text(["People and access"])
    expect(page.get_by_role("main").get_by_text("Settings", exact=True)).to_have_count(0)
    expect(button(page)).to_have_count(0)
    axe(page)


def test_more_names_fit_and_the_current_one_is_in_view(page, live_server, admin, four_more):
    for width in (1800, 1440, 1280, 1200):
        page.set_viewport_size({"width": width, "height": 900})
        go(page, live_server, "/access")
        expect(names(page).get_by_role("tab")).to_have_count(len(in_the_menu(page, live_server)))
        viewport_bounds(page, width)
        assert names(page).evaluate("e => e.scrollWidth <= e.clientWidth")
    long = tab(page, LONG)
    assert "lucide-package" in (long.locator("svg").get_attribute("class") or "")
    expect(long.get_by_title(LONG)).to_be_visible()
    # a low window: the list scrolls by itself, and opens at the current name
    page.set_viewport_size({"width": 1280, "height": 400})
    go(page, live_server, "/audit-log")
    assert names(page).evaluate("e => e.scrollHeight > e.clientHeight && e.scrollTop > 0")
    expect(tab(page, "Audit log")).to_be_in_viewport(ratio=1)
    assert page.evaluate("scrollY") == 0


def test_the_buttons_of_a_service_account_stand_beside_each_other(page, live_server, admin):
    owner = User.objects.get(username="u4a-administrator")
    User.objects.create(username="ci-bot", is_service_account=True, service_account_owner=owner)
    for width in (1440, 1280, 1000):
        page.set_viewport_size({"width": width, "height": 900})
        go(page, live_server, "/service-accounts")
        row = page.get_by_role("row").filter(has_text="ci-bot")
        tokens = row.get_by_role("button", name="Tokens", exact=True).bounding_box()
        deactivate = row.get_by_role("button", name="Deactivate", exact=True).bounding_box()
        cell = row.get_by_role("cell").last.bounding_box()
        assert tokens and deactivate and cell
        assert tokens["y"] == deactivate["y"], width
        assert tokens["x"] + tokens["width"] < deactivate["x"], width
        assert deactivate["x"] + deactivate["width"] <= cell["x"] + cell["width"], width


def test_the_audit_log_shows_its_whole_target_beside_the_list(page, live_server, admin):
    """Which environment was restarted; the type of the target waits among the optional columns."""
    page.set_viewport_size({"width": 1280, "height": 900})
    go(page, live_server, "/audit-log")
    expect(page.get_by_role("columnheader", name=re.compile("^Target Resize"))).to_be_visible()
    expect(page.get_by_role("columnheader", name=re.compile("^Target type"))).to_have_count(0)


@pytest.mark.parametrize("path", ["/access", "/roles", "/modules", "/audit-log"])
def test_a_table_beside_the_list_shows_every_column_it_has_at_first(page, live_server, admin, path):
    User.objects.create(username="long", first_name="Maximiliana", last_name="Featherstonehaugh")
    for width in (1440, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        go(page, live_server, path)
        # each heading and value ends before the table's edge, a heading before the column button
        page.wait_for_function(
            """() => {
              const frame = document.querySelector("main [role=region][tabindex='0']");
              const edge = frame.getBoundingClientRect().left + frame.clientWidth;
              const button = frame.querySelector('button[aria-label="Optional columns"]')
                .getBoundingClientRect().left;
              const ends = (cell) => {
                const text = document.createRange();
                text.selectNodeContents(cell.querySelector('div, span') ?? cell);
                return text.getBoundingClientRect().right;
              };
              const cells = [...frame.querySelectorAll('td[data-column]')];
              return cells.length && cells.every((td) => ends(td) <= edge)
                && [...frame.querySelectorAll('th[data-column]')].every((th) => ends(th) <= button);
            }""",
            timeout=3000,
        )
        region = page.locator("main [role=region][tabindex='0']")
        assert region.evaluate("e => e.scrollWidth <= e.clientWidth")


def test_the_list_stays_while_the_page_scrolls(page, live_server, admin):
    page.set_viewport_size({"width": 1280, "height": 700})
    go(page, live_server, "/configuration")
    page.mouse.move(900, 500)
    page.mouse.wheel(0, 5000)
    page.wait_for_function("() => scrollY > 300")
    header = page.locator("header").bounding_box()
    box = names(page).bounding_box()
    assert header and box
    assert header["height"] <= box["y"] <= header["height"] + 20


@pytest.mark.parametrize("width", [1199, 1000, 375])
def test_a_narrow_window_has_a_button_that_opens_the_names(page, live_server, admin, width):
    page.set_viewport_size({"width": width, "height": 800})
    go(page, live_server, "/roles")
    expect(names(page)).to_have_count(0)
    trigger = button(page)
    expect(trigger).to_have_text("Settings pages")  # the title above says which one is open
    trigger.focus()
    page.keyboard.press("Enter")
    items = page.get_by_role("menuitem")
    expect(items).to_have_text(list(in_the_menu(page, live_server)))
    page.keyboard.press("Escape")
    expect(items).to_have_count(0)
    expect(trigger).to_be_focused()
    trigger.click()
    page.get_by_role("menuitem", name="Security", exact=True).click()
    page.wait_for_url("**/security")
    expect(items).to_have_count(0)
    expect(trigger).to_be_visible()
    settled(page)
    viewport_bounds(page, width)
    axe(page)


def test_another_width_keeps_the_page_and_what_was_typed(page, live_server, admin):
    page.set_viewport_size({"width": 1200, "height": 800})
    go(page, live_server, "/security")
    expect(names(page)).to_be_visible()
    field = page.get_by_label("Sign out after inactivity (minutes)", exact=True)
    field.fill("47")
    page.set_viewport_size({"width": 1199, "height": 800})
    expect(button(page)).to_be_visible()
    expect(field).to_have_value("47")
    page.set_viewport_size({"width": 1200, "height": 800})
    expect(names(page)).to_be_visible()
    expect(field).to_have_value("47")


def test_the_arrows_move_and_enter_opens(page, live_server, admin):
    go(page, live_server, "/access")
    tab(page, "People and access").focus()
    for _ in range(3):
        page.keyboard.press("ArrowDown")
    expect(tab(page, "Security")).to_be_focused()
    page.wait_for_timeout(300)
    assert page.url.endswith("/access")
    page.keyboard.press("Enter")
    page.wait_for_url("**/security")
    settled(page)
    expect(tab(page, "Security")).to_have_attribute("aria-selected", "true")
    # the arrows go past the headings "Projects" and "Alerts" as if they were not there
    tab(page, "Security").focus()
    for _ in range(5):
        page.keyboard.press("ArrowDown")
    expect(tab(page, "Alert rules")).to_be_focused()
    expect(tab(page, "Alert rules")).to_have_accessible_description("Alerts")
    # one Tab leaves the list for the page
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.closest('[role=tabpanel]') !== null")


def test_a_name_opens_in_a_new_browser_tab(page, live_server, admin):
    go(page, live_server, "/access")
    for click in ({"modifiers": ["ControlOrMeta"]}, {"button": "middle"}):
        with page.context.expect_page() as opened:
            tab(page, "Roles").click(**click)
        opened.value.wait_for_url("**/roles")
        opened.value.close()
        assert page.url.endswith("/access")
    expect(tab(page, "People and access")).to_have_attribute("aria-selected", "true")


@pytest.mark.parametrize("path", ["/roles", "/security"])
def test_nothing_moves_while_a_page_loads(page, live_server, admin, path):
    places = """() => ['main h1', '[role=tablist]'].map((s) => {
      const b = document.querySelector(s).getBoundingClientRect();
      return [document.querySelector(s).textContent, b.x, b.y, b.width, b.height];
    })"""
    page.add_init_script(
        """window.__cls = 0; new PerformanceObserver((l) => { for (const e of l.getEntries())
        if (!e.hadRecentInput) window.__cls += e.value; })
        .observe({type: 'layout-shift', buffered: true});"""
    )
    held: list[Route] = []
    data = re.compile(r"/api/v1/")
    page.route(data, lambda route: held.append(route))
    page.goto(live_server.url + path, wait_until="commit")
    page.wait_for_selector("[role=tablist] [role=tab]")
    page.wait_for_timeout(600)
    first = page.evaluate(places)
    for route in held:
        route.continue_()
    page.unroute(data)
    settled(page)
    page.wait_for_timeout(600)
    assert page.evaluate(places) == first
    assert page.evaluate("window.__cls") == 0


def test_settings_opens_its_first_page_and_back_leaves_it(page, live_server, admin):
    go(page, live_server, "/projects?view=list")
    page.goto(live_server.url + "/settings")
    page.wait_for_url("**/access")
    settled(page)
    page.go_back()
    page.wait_for_url("**/projects*")


def test_a_record_has_no_list_and_its_breadcrumb_leads_back(page, live_server, admin):
    row = Setting.objects.get(key="base.list_page_size")
    go(page, live_server, f"/configuration/{row.pk}")
    expect(names(page)).to_have_count(0)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    crumbs.get_by_role("link", name="Configuration", exact=True).click()
    page.wait_for_url("**/configuration")
    expect(tab(page, "Configuration")).to_have_attribute("aria-selected", "true")
