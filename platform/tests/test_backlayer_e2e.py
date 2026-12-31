"""The spare history entry of an open layer (web/src/lib/back-layers.ts) goes when the page is
loaded again with the layer open: nothing is open then, and one Back leaves the page."""

import re

import pytest
from playwright.sync_api import expect

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5r3c2_e2e import add_server, start
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


@pytest.mark.parametrize("load", ["reload", "goto"])
def test_a_load_with_a_layer_open_leaves_no_spare_entry(page, live_server, ui_world, load):
    url = start(page, live_server, ui_world, 1280, "/hosts?view=card")
    page.context.new_cdp_session(page).send("Emulation.setCPUThrottlingRate", {"rate": 4})
    add_server(page)
    page.wait_for_function("history.state.__layer")
    page.reload() if load == "reload" else page.goto(url)
    settled(page)
    page.wait_for_function("!history.state?.__layer", timeout=10_000)
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.go_back()
    expect(page).to_have_url(re.compile(r"/attention$"))
