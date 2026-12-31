"""M06-5d: the defects found in the 5c walk, as layout checks (1440 and 1280 px)."""

from typing import Any

import pytest
from playwright.sync_api import Page

from base.tests.outbox_helpers import committed
from fleet.operations import services

from .test_jitter_e2e import open_page
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
WIDTHS = (1440, 1280)


def hook_page(page: Page, live_server: Any, width: int) -> None:
    from monitoring.models import Channel

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/channels/{Channel.objects.get(name='Partner hook').pk}")
    settled(page)


def edit(page: Page) -> None:
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Discard changes").wait_for()


@pytest.fixture
def hook(page, live_server, ui_world):
    from monitoring.tests.channel_helpers import webhook_channel

    open_page(page, live_server, ui_world, "/attention")
    channel = webhook_channel("https://93.184.216.34", name="Partner hook")
    channel.set_secret("header_value_x-team", "ops")
    return channel


@pytest.mark.parametrize("width", WIDTHS)
def test_rules_list_fits_its_frame(page, live_server, ui_world, width):
    open_page(page, live_server, ui_world, "/attention")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/alert-rules")
    settled(page)
    seen = page.evaluate("""() => {
      const frame = document.querySelector('main [role=region]').getBoundingClientRect();
      const cell = [...document.querySelectorAll('tbody tr:first-child td')]
        .find(td => td.textContent.includes('Good measurements to close')).getBoundingClientRect();
      return {frame: frame.right, cell: cell.right};
    }""")
    assert seen["cell"] <= seen["frame"] + 1, seen


@pytest.mark.parametrize("width", WIDTHS)
def test_channel_form_names_the_headers_table_once(page, live_server, hook, width):
    hook_page(page, live_server, width)
    edit(page)
    shown = page.evaluate("""() => [...document.querySelectorAll('main h2, main caption')]
      .filter(e => e.textContent.trim() === 'Extra headers').length""")
    assert shown == 1


@pytest.mark.parametrize("width", WIDTHS)
def test_edit_inputs_follow_decision_0122(page, live_server, hook, width):
    """At rest no line; hover draws the thin line; focus turns it accent (0122, 11 Nov)."""
    hook_page(page, live_server, width)
    edit(page)
    probe = """() => {
      const s = getComputedStyle(document.querySelector('main input[name=url]'));
      return s.borderBottomColor;
    }"""
    assert page.evaluate(probe).startswith("rgba(0, 0, 0, 0)")
    page.locator("main input[name=url]").hover()
    page.wait_for_timeout(300)
    assert not page.evaluate(probe).startswith("rgba(0, 0, 0, 0)")


@pytest.mark.parametrize("width", WIDTHS)
def test_a_boolean_sits_in_the_value_column(page, live_server, hook, width):
    hook_page(page, live_server, width)
    edit(page)
    gap = page.evaluate("""() => {
      const box = document.querySelector('main input[name=allow_private]');
      const value = box.closest('dd').getBoundingClientRect();
      return box.getBoundingClientRect().left - value.left;
    }""")
    assert 0 <= gap < 24, gap


@pytest.mark.parametrize("width", WIDTHS)
def test_the_reason_does_not_cover_the_form(page, live_server, ui_world, width):
    # a step that cannot be run again keeps its grey Retry, with the reason
    stuck = ui_world["operations"][0]
    for state in ("queued", "running", "needs_attention"):
        services.transition(stuck, state)
    open_page(page, live_server, ui_world, "/attention")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/operations/{stuck.pk}")
    settled(page)
    page.get_by_role("button", name="Retry").hover()
    page.wait_for_timeout(300)
    rects = page.evaluate("""() => {
      const r = e => e.getBoundingClientRect();
      const tip = document.querySelector('[role=tooltip]');
      return {tip: r(tip).bottom, sheet: r(document.querySelector('main article > div')).top,
              shown: getComputedStyle(tip).visibility};
    }""")
    assert rects["shown"] == "visible"
    assert rects["tip"] <= rects["sheet"] + 1, rects


@pytest.mark.parametrize("width", WIDTHS)
def test_pager_on_the_breadcrumb_row_actions_on_the_second(page, live_server, hook, width):
    hook_page(page, live_server, width)
    rows = page.evaluate("""() => {
      const row = id => document.getElementById(id).closest('[data-page-frame] > div');
      return {pager: row("record-pager") === row("record-actions"),
              actions: row("record-buttons") !== row("record-pager")};
    }""")
    assert rows == {"pager": True, "actions": True}
