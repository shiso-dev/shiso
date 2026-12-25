"""The app switcher in a real browser: which app a page is in, the header's fit, home, phone."""

import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.mail_server.models import MailServer
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page  # noqa: PLC0414

pytestmark = [pytest.mark.e2e, committed]


def start(page: Page, live_server: Any, ui_world: Any, role: str = "administrator") -> None:
    authenticate(page, live_server, ui_world["users"][role])


def go(page: Page, live_server: Any, path: str) -> None:
    page.goto(live_server.url + path)
    settled(page)


def header(page: Page) -> Any:
    return page.locator("header")


def menu(page: Page) -> Any:
    return page.get_by_role("navigation", name="Main menu")


def app_name(page: Page, name: str) -> None:
    button = header(page).get_by_role("button", name=f"{name}: switch app", exact=True)
    expect(button).to_be_visible()


def incident_of(ui_world: Any) -> Any:
    return make_incident(environment=ui_world["prod"])


def test_the_app_follows_the_way_in(page, live_server, ui_world):
    incident = incident_of(ui_world)
    start(page, live_server, ui_world)
    go(page, live_server, "/")
    # Attention is in no app: right after sign-in it shows the first one's menus
    app_name(page, "Projects")
    page.get_by_role("link", name="All apps").click()
    page.get_by_role("navigation", name="Apps").get_by_role("link", name="Projects").click()
    settled(page)
    app_name(page, "Projects")
    go(page, live_server, f"/environments/{ui_world['prod'].pk}")
    app_name(page, "Projects")
    # No environment page links to its incidents yet: the step an in-app link would take, with its
    # trail, is put into the history as the router writes it.
    page.evaluate(
        """([environment, incident]) => {
          const state = { ...history.state, key: 'walk', __TSR_key: 'walk',
            __TSR_index: history.state.__TSR_index + 1,
            breadcrumbs: [{ label: 'Environment', href: environment },
              { label: 'Incident', href: incident }] };
          history.pushState(state, '', incident);
          dispatchEvent(new PopStateEvent('popstate', { state }));
        }""",
        [f"/environments/{ui_world['prod'].pk}", f"/incidents/{incident.pk}"],
    )
    expect(page).to_have_url(f"{live_server.url}/incidents/{incident.pk}")
    settled(page)
    app_name(page, "Projects")
    page.reload()
    settled(page)
    app_name(page, "Projects")
    page.go_back()
    settled(page)
    page.go_forward()
    settled(page)
    app_name(page, "Projects")
    # the same incident in a new tab has its own app
    # a new tab starts with nothing kept for the tab
    go(page, live_server, "/preferences")
    page.evaluate("sessionStorage.clear()")
    go(page, live_server, f"/incidents/{incident.pk}")
    app_name(page, "Monitoring")


def test_the_apps_name_lists_the_apps(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/projects")
    header(page).get_by_role("button", name="Projects: switch app").click()
    entries = page.get_by_role("menuitem")
    expect(entries).to_have_text(["Projects", "Servers", "Monitoring", "Settings"])
    expect(entries.first).to_have_attribute("aria-current", "page")
    axe(page)
    entries.filter(has_text="Servers").click()
    expect(page).to_have_url(live_server.url + "/hosts")
    settled(page)
    app_name(page, "Servers")
    expect(menu(page).get_by_role("link")).to_have_text(["Servers", "Discovery", "Operations"])


def test_attention_and_search_open_the_pages_own_app(page, live_server, ui_world):
    incident = incident_of(ui_world)
    start(page, live_server, ui_world)
    go(page, live_server, "/attention")
    page.get_by_role("main").get_by_role("link", name=incident.subject).first.click()
    settled(page)
    app_name(page, "Monitoring")
    page.keyboard.press("Control+k")
    page.get_by_role("combobox").fill("Acme ERP / Production")
    page.get_by_role("option", name="Acme ERP / Production").first.click()
    settled(page)
    app_name(page, "Projects")


@pytest.mark.parametrize("width", [1800, 1440, 1280])
def test_every_entry_shows_and_the_right_side_stays(page, live_server, ui_world, width):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 900})
    right = []
    for path in ("/projects", "/clients", "/hosts", "/incidents", "/access", "/attention", "/home"):
        page.goto(live_server.url + path)
        settled(page)
        expect(menu(page).get_by_role("button", name="More")).to_have_count(0)
        right.append(
            page.evaluate("""() => ['Attention', 'Search', 'Theme', 'Account menu'].map(n => {
              const e = [...document.querySelectorAll('header a, header button')].find(x =>
                  x.getAttribute('aria-label') === n || x.textContent.startsWith(n));
              const r = e.getBoundingClientRect();
              return [Math.round(r.x), Math.round(r.width)];
            })""")
        )
    assert all(r == right[0] for r in right), right
    xs = [x for x, _ in right[0]]
    assert xs == sorted(xs)


def test_a_narrow_window_moves_the_last_entries_into_more(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/hosts")
    page.set_viewport_size({"width": 800, "height": 900})
    more = menu(page).get_by_role("button", name="More")
    expect(more).to_be_visible()
    more.click()
    expect(page.get_by_role("menuitem", name="Operations")).to_be_visible()
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1440, "height": 900})
    expect(more).to_have_count(0)
    expect(menu(page).get_by_role("link", name="Operations")).to_be_visible()


@pytest.mark.parametrize("how", ["button", "Escape", "Back"])
def test_home_and_back_keeps_address_and_trail(page, live_server, ui_world, how):
    start(page, live_server, ui_world)
    go(page, live_server, "/environments?kind=staging")
    crumbs = page.get_by_role("navigation", name="Breadcrumb").all_inner_texts()
    before = page.url
    page.get_by_role("link", name="All apps").click()
    settled(page)
    if how == "button":
        page.get_by_role("button", name="Previous view").click()
    elif how == "Escape":
        page.keyboard.press("Escape")
    else:
        page.go_back()
    expect(page).to_have_url(before)
    settled(page)
    assert page.get_by_role("navigation", name="Breadcrumb").all_inner_texts() == crumbs


def test_home_opened_directly_has_no_previous_view(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/home")
    expect(page.get_by_role("button", name="Previous view")).to_have_count(0)


def test_a_changed_record_is_saved_before_home(page, live_server, ui_world):
    server = MailServer.objects.create(
        name="Outgoing", host="smtp.example.com", from_address="ops@example.com"
    )
    start(page, live_server, ui_world)
    go(page, live_server, f"/mail-servers/{server.pk}")
    main = page.get_by_role("main")
    main.get_by_role("button", name="Edit", exact=True).click()
    main.get_by_label(re.compile(r"^Name\b")).fill("Renamed")
    page.get_by_role("link", name="All apps").click()
    expect(page).to_have_url(live_server.url + "/home")
    server.refresh_from_db()
    assert server.name == "Renamed"


def test_typing_on_home_opens_the_search(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/home")
    page.keyboard.type("ro")
    expect(page.get_by_role("combobox")).to_have_value("ro")
    expect(page.get_by_role("option", name="Roles").first).to_contain_text("Settings")


def test_keys_and_accessibility_of_home(page, live_server, ui_world):
    start(page, live_server, ui_world)
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        go(page, live_server, "/home")
        axe(page)
    tiles = page.get_by_role("navigation", name="Apps").get_by_role("link")
    tiles.nth(0).focus()
    page.keyboard.press("ArrowRight")
    expect(tiles.nth(1)).to_be_focused()
    page.keyboard.press("End")
    expect(tiles.last).to_be_focused()
    page.keyboard.press("Enter")
    settled(page)


@pytest.mark.parametrize("width", [375, 320])
def test_the_phone_menu(page, live_server, ui_world, width):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 800})
    go(page, live_server, "/projects")
    switcher = page.get_by_role("button", name="Projects: switch app")
    attention = header(page).get_by_role("link", name="Attention")
    account = page.get_by_role("button", name="Account menu")
    boxes = [e.bounding_box() for e in (switcher, attention, account)]
    assert all(b and b["width"] >= 44 and b["height"] >= 44 for b in boxes), boxes
    # one first row: the three of them share it
    middles = [b["y"] + b["height"] / 2 for b in boxes if b]
    assert max(middles) - min(middles) < 2, boxes
    viewport_bounds(page, width)
    switcher.click()
    # the app's own entries, then the other apps
    apps = page.get_by_role("group", name="Apps").get_by_role("menuitem")
    expect(apps).to_have_text(["Servers", "Monitoring", "Settings"])
    expect(page.get_by_role("menuitem", name="Clients")).to_be_visible()
    apps.filter(has_text="Servers").click()
    expect(page).to_have_url(live_server.url + "/hosts")
    settled(page)
    viewport_bounds(page, width)
    go(page, live_server, "/incidents")  # the longest name: still one row
    longest = page.get_by_role("button", name="Monitoring: switch app")
    tops = [e.bounding_box()["y"] for e in (longest, attention, account)]
    assert max(tops) - min(tops) < 2, tops
    page.get_by_role("link", name="All apps").click()
    expect(page).to_have_url(live_server.url + "/home")
    viewport_bounds(page, width)


@pytest.mark.parametrize("width, per_row", [(1280, 6), (700, 4), (375, 4), (320, 4)])
def test_tiles_in_a_row_and_no_name_cut(page, live_server, ui_world, width, per_row):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 900})
    go(page, live_server, "/home")
    # twelve tiles: the four there are, drawn three times
    measured = page.evaluate("""() => {
      const list = document.querySelector('nav[aria-label=Apps] ul');
      const items = [...list.children];
      for (let i = 0; i < 2; i++) items.forEach(li => list.append(li.cloneNode(true)));
      const top = list.children[0].getBoundingClientRect().top;
      const row = [...list.children].filter(li => li.getBoundingClientRect().top === top);
      const cut = [...list.querySelectorAll('a *')].some(e => e.scrollWidth > e.clientWidth + 1
        && getComputedStyle(e).overflow !== 'visible');
      return [row.length, cut];
    }""")
    assert measured == [per_row, False]
    viewport_bounds(page, width)


def test_old_addresses_still_open(page, live_server, ui_world):
    start(page, live_server, ui_world)
    env = ui_world["prod"]
    # a real project: the list reads its name for the filter it shows
    of_project = f"/environments?project={env.project_id}"
    for path in ("/", "/settings", "/alerts", f"/clients/{env.client_id}", of_project):
        go(page, live_server, path)


def test_one_apps_menus_stay_in_place(page, live_server, ui_world):
    start(page, live_server, ui_world)
    seen = []
    for path in ("/hosts", "/operations", "/discovery"):
        go(page, live_server, path)
        seen.append(
            menu(page).evaluate(
                """nav => [...nav.children].map(e => {
                  const r = e.getBoundingClientRect();
                  return [Math.round(r.x), Math.round(r.width)];
                })"""
            )
        )
    assert all(boxes == seen[0] for boxes in seen), seen


def test_escape_on_home_closes_the_open_menu_first(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/projects")
    page.get_by_role("link", name="All apps").click()
    settled(page)
    page.get_by_role("button", name="Account menu").click()
    expect(page.get_by_role("menu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("menu")).to_have_count(0)
    expect(page).to_have_url(live_server.url + "/home")
    page.keyboard.press("Escape")
    expect(page).to_have_url(live_server.url + "/projects")


def test_typing_an_apps_name_lists_its_pages(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/home")
    page.keyboard.type("monitoring")
    for name in ("Incidents", "Delivery log"):
        expect(page.get_by_role("option", name=name).first).to_be_visible()


def test_after_signing_out_attention_shows_the_first_app(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/incidents")
    app_name(page, "Monitoring")
    page.get_by_role("button", name="Account menu").click()
    page.get_by_role("menuitem", name="Sign out").click()
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible()
    start(page, live_server, ui_world)
    go(page, live_server, "/attention")
    app_name(page, "Projects")


@pytest.mark.parametrize("width", [730, 900])
def test_more_can_be_clicked_just_above_the_phone_width(page, live_server, ui_world, width):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 900})
    go(page, live_server, "/hosts")
    more = menu(page).get_by_role("button", name="More", exact=True)
    if more.count():
        more.click(timeout=5000)
        expect(page.get_by_role("menu", name="More")).to_be_visible()
        page.keyboard.press("Escape")
    else:
        expect(menu(page).get_by_role("link", name="Operations")).to_be_visible()
    viewport_bounds = page.evaluate("document.documentElement.scrollWidth - innerWidth")
    assert viewport_bounds <= 0
