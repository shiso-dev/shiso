"""Attention in the built browser app: a filter stays on the way back, and the one line of the
environments that nobody checked opens exactly them (packet attlist)."""

import re

import pytest
from playwright.sync_api import Page, expect

from base.tenancy.models import Environment
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_attention_counts_once import shared
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_filter_by_client_open_an_item_and_come_back(page: Page, live_server, ui_world):
    make_incident(environment=ui_world["prod"], subject="Acme is down")
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/attention")
    table = page.locator("main table")
    expect(table.get_by_role("link", name="30 environments")).to_be_visible()
    box = page.get_by_role("combobox", name="Search this list")
    box.fill("acme tr")
    page.get_by_role("button", name="Search client for: acme tr").click()
    expect(table.get_by_role("link", name="Acme is down")).to_be_visible()
    expect(table.get_by_role("link", name="29 environments")).to_have_count(0)
    address = page.url
    assert "search_field=client" in address
    table.get_by_role("link", name="Acme is down").click()
    expect(page).not_to_have_url(address)
    page.go_back()
    expect(page).to_have_url(address)
    expect(table.get_by_role("link", name="Acme is down")).to_be_visible()


def test_the_line_of_unchecked_environments_opens_them_and_back(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    client = ui_world["prod"].client_id
    page.goto(f"{live_server.url}/attention?client={client}")
    expect(page.get_by_role("button", name="Remove filter: Client: Acme Trading")).to_be_visible()
    page.locator("main table").get_by_role("link", name="29 environments").click()
    expect(page).to_have_url(f"{live_server.url}/environments?filter=not_checked&client={client}")
    expect(page.get_by_role("button", name="Remove filter: Not checked yet")).to_be_visible()
    expect(page.locator("main")).to_contain_text("of 29")
    expect(page.locator("main table")).not_to_contain_text("Beta ERP")
    page.go_back()
    expect(page.get_by_role("button", name="Remove filter: Client: Acme Trading")).to_be_visible()
    expect(page.locator("main table").get_by_role("link", name="29 environments")).to_be_visible()


def test_the_pager_walks_the_records_and_a_client_crumb_is_its_name(
    page: Page, live_server, ui_world
):
    make_incident(environment=ui_world["prod"], subject="Acme is down")
    beta = Environment.objects.get(name="Beta ERP / Production")
    shared("shared-odoo", "needs_separation", ui_world["prod"], beta)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/attention")
    table = page.locator("main table")
    expect(table.get_by_role("link", name=re.compile(r"\d+ environments"))).to_be_visible()
    records = page.locator("main tbody tr").count() - 1  # all but the line of environments
    table.get_by_role("link", name="Acme is down").click()
    expect(page.get_by_role("group", name="Records in this list")).to_contain_text(f"/ {records}")
    page.go_back()
    table.get_by_role("link", name="Acme Trading and 1 more").click()
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    expect(page.get_by_role("heading", level=1, name="Acme Trading")).to_be_visible()
    expect(crumbs).not_to_contain_text("and 1 more")


def test_page_two_of_a_search_comes_back_from_a_client_and_starts_anew(
    page: Page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/attention?search=acme")  # a search shows each environment
    table = page.locator("main table")
    page.get_by_role("button", name="Next page").click()
    expect(page).to_have_url(re.compile(r"start=25"))
    expect(page.locator("main")).to_contain_text("26–")
    address = page.url
    assert "search=acme" in address
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    back = (page.go_back, lambda: crumbs.get_by_role("link", name="Attention").click())
    for leave in back:
        table.get_by_role("link", name="Acme Trading").first.click()
        expect(page.get_by_role("heading", level=1, name="Acme Trading")).to_be_visible()
        leave()
        expect(page).to_have_url(address)
        expect(page.locator("main")).to_contain_text("26–")
    box = page.get_by_role("combobox", name="Search this list")
    box.press("Backspace")  # the search is a tag: Backspace in the empty box removes it
    expect(page).to_have_url(live_server.url + "/attention")
    expect(table.get_by_role("link", name="30 environments")).to_be_visible()
