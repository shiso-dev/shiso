"""Attention in the built browser app: the number opens "Urgent and mine", the chip can be removed,
and "Dealt with" takes a failed operation off the list."""

import pytest
from playwright.sync_api import Page, expect

from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host
from fleet.tests.operations_helpers import set_state

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_number_page_chip_and_dealt_with(page: Page, live_server, ui_world):
    failed = ui_world["operations"][0]
    set_state(Operation.objects.filter(pk=failed.pk), "failed")
    make_host("spare-server")  # waits to enrol: on the page, not in the number
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/")
    table = page.locator("main table")
    chip = page.get_by_role("button", name="Remove filter: Urgent and mine")
    number = page.get_by_role("link", name="Attention, 3", exact=True)  # one failed, two to approve

    number.click()
    expect(chip).to_be_visible()
    expect(table.get_by_role("row").filter(has_text="Failed")).to_have_count(1)
    expect(table).not_to_contain_text("spare-server")
    chip.click()
    expect(table).to_contain_text("spare-server")
    expect(chip).to_have_count(0)

    page.goto(f"{live_server.url}/operations/{failed.pk}")
    page.locator("main").get_by_role("button", name="Dealt with", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("textbox", name="Note").fill("Done by hand")
    dialog.get_by_role("button", name="Dealt with", exact=True).click()
    expect(dialog).to_have_count(0)
    page.goto(live_server.url + "/attention")
    expect(page.get_by_role("link", name="Attention, 2", exact=True)).to_be_visible()
    expect(table).to_contain_text("spare-server")
    expect(table.get_by_role("row").filter(has_text="Failed")).to_have_count(0)
