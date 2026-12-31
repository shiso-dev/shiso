"""Filters of one group mean "or" in the browser (packet statusor): the menu's lines, one tag for
a group, a favourite's refused name and the focus after its deletion."""

import pytest
from playwright.sync_api import Page, expect

from base.tests.outbox_helpers import committed

from .test_lists1_e2e import chip, patient, query, start
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
__all__ = ["patient"]


def menu(page: Page):
    page.get_by_role("button", name="Search options").click()
    return page.get_by_role("region", name="Filters")


def pick(page: Page, *names: str) -> None:
    filters = menu(page)
    for name in names:
        filters.get_by_role("button", name=name, exact=True).click()
    page.keyboard.press("Escape")


def test_two_filters_of_a_group_are_one_or_tag(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments?page_size=100")
    rows = page.locator("main tbody tr")
    # the menu: a line before each further group
    expect(menu(page).locator("hr + button")).to_contain_text(["Not checked yet"])
    page.keyboard.press("Escape")
    pick(page, "Production")
    expect(chip(page, "Production")).to_be_visible()
    expect(rows).to_have_count(2)
    pick(page, "Staging")
    both = chip(page, "Production or Staging")
    expect(both).to_be_visible()
    expect(page.locator("[data-search-box] [data-cross]")).to_have_count(1)
    expect(page.locator("main table")).to_contain_text("Staging 01")
    expect(page.locator("main table")).to_contain_text("Beta ERP / Production")
    pick(page, "Not checked yet")
    expect(page.locator("[data-search-box] [data-cross]")).to_have_count(2)
    box.focus()
    box.press("Backspace")
    expect(chip(page, "Not checked yet")).to_have_count(0)
    expect(both).to_be_visible()
    both.click()
    expect(page.locator("[data-search-box] [data-cross]")).to_have_count(0)


def save_as(page: Page, name: str) -> None:
    page.get_by_role("button", name="Save current search").click()
    page.get_by_label("Favourite name").fill(name)
    page.get_by_role("button", name="Save", exact=True).click()


def test_a_favourite_keeps_its_rows_its_name_and_the_focus(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments?filter=production")
    page.get_by_role("button", name="Search options").click()
    save_as(page, "Live")
    favourite = page.get_by_role("button", name="Live", exact=True)
    expect(favourite).to_be_visible()
    # the same name again: said at the field
    save_as(page, "live")
    field = page.get_by_label("Favourite name")
    expect(field).to_have_accessible_description("You already have a favourite with this name.")
    expect(field).to_be_focused()
    expect(favourite).to_have_count(1)
    # a filter of the same group, added to the favourite, narrows it
    favourite.click()
    pick(page, "Staging")
    expect(chip(page, "Staging")).to_be_visible()
    expect(page.locator("main")).to_contain_text("No environments match these filters.")
    assert query(page)["filter"] == ["production,staging~1"]
    page.get_by_role("button", name="Remove Live").click()
    expect(chip(page, "Staging")).to_be_visible()
    assert query(page)["filter"] == ["staging"]
    # deleted: the focus is in the box, and the name is free again at once
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Delete Live").click()
    expect(box).to_be_focused()
    page.wait_for_timeout(500)
    expect(box).to_be_focused()
    page.get_by_role("button", name="Search options").click()
    if not page.get_by_role("button", name="Save current search").is_visible():
        page.get_by_role("button", name="Search options").click()
    save_as(page, "Live")
    expect(favourite).to_be_visible()
