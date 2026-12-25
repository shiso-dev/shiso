"""The custom filter on a record field, words a record field did not take, and narrow pages."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Client, Project
from base.tests.outbox_helpers import committed
from monitoring.logs import transport
from monitoring.tests.test_logs import serve

from .test_logs_e2e import Fake
from .test_pagetop_e2e import box, open_page
from .test_pagetop_repairs_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page  # noqa: PLC0414
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]

LAYER = "e => Number(getComputedStyle(e).zIndex)"


def test_a_client_filter_from_the_window_gives_rows_and_names_them(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/environments?view=list")
    page.get_by_role("button", name="Search options", exact=True).click()
    panel = page.get_by_role("dialog", name="Search options", exact=True)
    panel.get_by_role("button", name="Add custom filter", exact=True).click()
    choose(page, "Field", "Client")
    field = panel.get_by_role("combobox", name="Value", exact=True)
    column = panel.get_by_role("region", name="Filters")
    assert box(field)["right"] <= box(column)["right"]
    assert abs(box(field)["width"] - box(panel.locator("[id$=-operator]"))["width"]) < 2
    assert field.evaluate("e => getComputedStyle(e).borderRadius") != "0px"
    field.click()
    page.get_by_role("option", name="Search more…").click()
    window = page.get_by_role("dialog", name="Search: Client")
    expect(window.locator("tbody tr").first).to_be_visible()
    # the window lies above the panel it was opened from
    over = window.locator("xpath=ancestor::*[@data-over-panel][1]")
    under = page.locator("#list-search-panel").locator("xpath=..")
    assert under.evaluate(LAYER) < over.evaluate(LAYER)
    window.get_by_role("link", name="Beta Foods").click()
    panel.get_by_role("button", name="Apply filter", exact=True).click()
    page.wait_for_url("**domain=*")
    for again in (True, False):  # the second time from the address
        expect(page.get_by_role("link", name="Beta ERP / Production")).to_be_visible()
        expect(page.get_by_role("link", name="Acme ERP / Production")).to_have_count(0)
        expect(page.get_by_text("Client: Beta Foods", exact=True)).to_be_visible()
        if again:
            page.reload()


def project_form(page: Any, live_server: Any, ui_world: Any) -> Any:
    # without environments, so that its client may change
    project = Project.objects.create(name="Spare", client=Client.objects.get(name="Acme Trading"))
    open_page(page, live_server, ui_world, f"/projects/{project.pk}")
    page.get_by_role("button", name="Edit", exact=True).click()
    return project, page.get_by_role("combobox", name="Client", exact=True)


@pytest.mark.parametrize("words", ["zzzz", "Twin"])
def test_words_that_name_no_one_record_are_never_saved(page, live_server, ui_world, words):
    for slug in ("one", "two"):
        Client.objects.create(name=f"Twin {slug}", slug=slug)
    project, field = project_form(page, live_server, ui_world)
    field.fill(words)
    page.wait_for_timeout(600)
    field.press("Control+s")
    expect(page.get_by_text("Choose one from the list.")).to_be_visible()
    expect(field).to_be_focused()
    expect(field).to_have_value(words)
    expect(page.get_by_text("Changes saved.")).to_have_count(0)
    # nor with another change, by the button, nor by leaving
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(field).to_be_focused()
    page.get_by_role("banner").get_by_role("link").first.click()
    expect(page.get_by_text("Choose one from the list.")).to_be_visible()
    assert f"/projects/{project.pk}" in page.url
    project.refresh_from_db()
    assert (project.name, project.client.name) == ("Spare", "Acme Trading")
    field.focus()
    field.press("Escape")
    expect(field).to_have_value("Acme Trading")
    expect(page.get_by_text("Choose one from the list.")).to_have_count(0)


def test_the_only_match_is_taken_by_the_save_shortcut(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects/new")
    page.get_by_role("textbox", name="Name", exact=True).fill("By shortcut")
    field = page.get_by_role("combobox", name="Client", exact=True)
    field.fill("Bet")
    field.press("Control+s")
    page.wait_for_url("**/projects/*?*")
    assert Project.objects.get(name="By shortcut").client.name == "Beta Foods"


@pytest.mark.parametrize("width", [800, 375])
def test_a_settings_page_without_a_list_has_no_empty_row(page, live_server, ui_world, width):
    open_page(page, live_server, ui_world, "/security", width)
    bar = page.locator("#record-bar")
    assert bar.count() == 1
    expect(bar).to_be_hidden()


@pytest.mark.parametrize("width", [1440, 1280])
def test_the_buttons_of_the_logs_bar_are_whole(page, live_server, ui_world, width):
    env = ui_world["envs"][0]
    serve(env)
    old = transport.use(Fake())
    try:
        open_page(page, live_server, ui_world, f"/environments/{env.pk}", width)
        page.get_by_role("tab", name="Logs").click()
        page.get_by_text("INFO acme odoo.modules.loading: loading").wait_for()
        export = page.get_by_role("button", name="Export", exact=True)
        card = export.locator("xpath=ancestor::*[@data-bare][1]")
        for button in (page.get_by_role("button", name="Live tail"), export):
            assert button.evaluate("e => e.scrollWidth <= e.clientWidth"), button
            assert box(button)["right"] <= box(card)["right"] + 0.5, button
    finally:
        transport.use(old)
