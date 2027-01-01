"""In the browser: the line under an environment's name moves nothing when it changes, and closing
after a wrong code cancels the operation."""

# ruff: noqa: F811
import re

import pytest
from playwright.sync_api import expect

from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from tests.test_service_buttons_e2e import (
    Odoo,
    agent_answers,
    code_field,
    confirm,
    operation,
    status_line,
    view,
    window,
)
from tests.test_u4a_e2e import ui_world as ui_world
from tests.test_web_e2e import page as page
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = [pytest.mark.e2e, committed, pytest.mark.usefixtures("one_connection")]


@pytest.mark.parametrize("width", [1440, 375])
def test_the_line_changes_and_nothing_moves(page, live_server, ui_world, width):
    odoo = Odoo(ui_world)
    view(page, live_server, ui_world["users"]["developer"], odoo.url, width)
    main = page.locator("main")
    line = main.get_by_role("status").first
    tabs = main.get_by_role("tablist").first
    expect(line).to_be_visible()
    top = tabs.bounding_box()["y"]
    dialog = window(page, "Stop...", "Stop Odoo", width)
    confirm(dialog, "Stop")
    expect(status_line(page, "^(Stop queued|Stopping since .*)$")).to_be_visible()
    assert tabs.bounding_box()["y"] == top
    agent_answers(operation())
    expect(line).to_contain_text("Stopped on purpose")
    assert tabs.bounding_box()["y"] == top


def test_cancel_after_a_wrong_code_leaves_nothing_waiting(page, live_server, ui_world):
    odoo = Odoo(ui_world, "prod")
    admin = ui_world["users"]["administrator"]
    view(page, live_server, admin, odoo.url, 1440)
    dialog = window(page, "Restart", "Restart Odoo", 1440)
    with clock(1):
        code_field(dialog).fill("000000" if code_at(add_totp(admin), 1) != "000000" else "111111")
        confirm(dialog, "Restart")
        expect(dialog.get_by_text(re.compile("code", re.I)).last).to_be_visible()
        expect(code_field(dialog)).to_have_attribute("aria-invalid", "true")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    expect(page.locator("main").get_by_role("status").first).not_to_contain_text("waits")
    assert operation().state == Operation.State.CANCELED
