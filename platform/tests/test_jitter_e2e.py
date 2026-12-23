"""Packet JITTER in the built browser app: page changes without shifts (decision 0175, 21 Dec)."""

import json
import re

import pytest
from playwright.sync_api import Page, Route, expect

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5r2a_e2e import look
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

BOX = """(selector) => {
  const el = document.querySelector(selector);
  if (!el) return null;
  const b = el.getBoundingClientRect();
  return [b.x, b.y, b.width, b.height].map((v) => Math.round(v * 10) / 10);
}"""


def box(page: Page, selector: str):
    return page.evaluate(BOX, selector)


def open_page(page: Page, live_server, ui_world, route: str) -> None:
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    page.goto(f"{live_server.url}{route}")
    settled(page)


def test_the_title_starts_at_the_same_x_whether_or_not_the_person_may_use_new(
    page, live_server, ui_world
):
    # A model that declares New keeps its place when the role cannot create (JITFIX-2: Operations
    # declares none, since its form has nothing to fill, so its title starts at the page edge).
    open_page(page, live_server, ui_world, "/projects?view=list")
    assert page.get_by_role("button", name=re.compile("^New")).count() >= 1
    with_new = box(page, "main h1")
    authenticate(page, live_server, ui_world["users"]["functional_consultant"])
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    assert page.get_by_role("button", name=re.compile("^New")).count() == 0
    assert box(page, "main h1")[0] == with_new[0]


def test_the_control_panel_is_as_tall_on_a_list_as_on_a_record(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    on_list = box(page, "[data-page-frame]")
    page.get_by_role("grid").get_by_role("link").first.click()
    page.wait_for_url("**/projects/*")
    settled(page)
    on_record = box(page, "[data-page-frame]")
    assert on_list[3] == on_record[3]
    assert box(page, "main h1") is not None


def test_nothing_moves_after_the_first_paint_of_a_list(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    page.goto(f"{live_server.url}/projects?view=list")
    page.wait_for_selector("tbody tr td")
    # The boxes of the headers and the first row's cells, over three animation frames.
    frames = page.evaluate(
        """() => new Promise((done) => {
          const cells = 'thead th, tbody tr:first-child td';
          const read = () => [...document.querySelectorAll(cells)].map((el) => {
            const b = el.getBoundingClientRect();
            return [b.x, b.y, b.width, b.height].map((v) => Math.round(v * 10) / 10);
          });
          const seen = [read()];
          const next = () => {
            seen.push(read());
            seen.length < 4 ? requestAnimationFrame(next) : done(seen);
          };
          requestAnimationFrame(next);
        })"""
    )
    settled(page)
    final = page.evaluate(
        """() => [...document.querySelectorAll('thead th, tbody tr:first-child td')].map((el) => {
          const b = el.getBoundingClientRect();
          return [b.x, b.y, b.width, b.height].map((v) => Math.round(v * 10) / 10);
        })"""
    )
    assert frames[0] == frames[1] == frames[2] == frames[3] == final


def test_the_menu_highlight_changes_before_the_new_page_has_its_data(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    held: list[Route] = []
    pattern = re.compile(r"/api/v1/.*operation")
    page.route(pattern, lambda route: held.append(route))
    menu = page.get_by_role("navigation", name="Main menu")
    menu.get_by_role("link", name="Operations", exact=True).click()
    expect(menu.get_by_role("link", name="Operations", exact=True)).to_have_attribute(
        "aria-current", "page", timeout=1000
    )
    # The old page is still there while the held reads are out.
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    for route in held:
        route.continue_()
    page.unroute(pattern)
    expect(page.get_by_role("heading", name="Operations", exact=True)).to_be_visible(timeout=10000)


def test_focus_lands_in_the_search_box_after_back_and_after_a_breadcrumb(
    page, live_server, ui_world
):
    open_page(page, live_server, ui_world, "/projects?view=list")
    search = page.get_by_role("combobox", name="Search this list")
    page.get_by_role("grid").get_by_role("link").first.click()
    page.wait_for_url("**/projects/*")
    settled(page)
    page.go_back()
    page.wait_for_url("**/projects?*")
    settled(page)
    expect(search).to_be_focused()
    page.get_by_role("grid").get_by_role("link").first.click()
    page.wait_for_url("**/projects/*")
    settled(page)
    page.get_by_role("navigation", name="Breadcrumb").get_by_role("link").first.click()
    page.wait_for_url("**/projects*")
    settled(page)
    expect(search).to_be_focused()


def test_switching_list_and_card_leaves_the_control_bar_where_it_was(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    bar = """() => {
      const r = (el) => {
        const b = el.getBoundingClientRect();
        return [b.x, b.y, b.width, b.height].map((v) => Math.round(v * 10) / 10);
      };
      const q = (s) => document.querySelector(s);
      return {
        search: r(q('[role=region][aria-label="List search and pages"] [class*=searchBox]')),
        pager: r(q('[role=region][aria-label="List search and pages"] [class*=pager]')),
        views: r(q('[role=region][aria-label="List search and pages"] [class*=viewChoice]')),
      };
    }"""
    in_list = page.evaluate(bar)
    page.goto(f"{live_server.url}/projects?view=card")
    settled(page)
    assert json.dumps(page.evaluate(bar)) == json.dumps(in_list)
