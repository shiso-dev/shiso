"""Packet JITFIX in the built browser app: the screens JITTER broke, repaired and measured."""

import re

import pytest
from playwright.sync_api import Route

from base.tests.outbox_helpers import committed

from .test_jitter_e2e import box, open_page
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5r2a_e2e import look
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

TABLE = "main [role=region][tabindex='0']"
BAR = '[data-page-frame] [role=region][aria-label="List search and pages"]'
DATA = re.compile(r"/api/v1/(attention|models/)")


def test_the_columns_fit_the_card_at_every_width_and_after_a_resize(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    for width in (1800, 1440, 1280, 1100, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function(
            """(sel) => {
              const f = document.querySelector(sel);
              const last = [...f.querySelectorAll('th')]
                .filter((th) => th.getBoundingClientRect().width > 40).at(-1);
              const edge = f.getBoundingClientRect().right;
              return f.scrollWidth <= f.clientWidth
                && Math.abs(last.getBoundingClientRect().right - edge) <= 2;
            }""",
            arg=TABLE,
            timeout=3000,
        )


def test_the_projects_list_has_no_horizontal_scrollbar_at_any_width(page, live_server, ui_world):
    # Three columns always fit: neither the grid nor the card around it scrolls sideways.
    open_page(page, live_server, ui_world, "/projects?view=list")
    for width in (1800, 1440, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function(
            """() => {
              const g = document.querySelector('main [role=grid]');
              const f = document.querySelector("main [role=region][tabindex='0']");
              return g.scrollWidth === g.clientWidth && f.scrollWidth === f.clientWidth;
            }""",
            timeout=3000,
        )


def test_the_search_bar_sits_in_the_control_panel_with_no_empty_row(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    assert page.locator(BAR).count() == 1
    title, bar, table = box(page, "main h1"), box(page, BAR), box(page, TABLE)
    assert bar[1] < title[1] + title[3] and bar[0] > title[0]  # one row, after the title
    assert 0 <= table[1] - (bar[1] + bar[3]) <= 24
    panel = box(page, "[data-page-frame]")
    assert table[1] >= panel[1] + panel[3] - 1


def test_the_new_slot_is_reserved_only_where_the_model_can_create(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/attention")
    edge = box(page, "[data-page-frame]")[0]
    assert box(page, "main h1")[0] == edge
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    assert box(page, "main h1")[0] > edge + 40


def test_attention_uses_the_same_control_bar_and_searches(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/attention")
    assert page.locator(BAR).count() == 1
    assert page.locator("main [class*=card] " + BAR.split("] ", 1)[1]).count() == 0
    rows = page.locator("tbody tr").count()
    page.get_by_role("combobox", name="Search this list").fill("Beta")
    page.keyboard.press("Enter")
    page.wait_for_function(
        "(n) => document.querySelectorAll('tbody tr').length < n", arg=rows, timeout=5000
    )
    texts = page.locator("tbody tr").all_text_contents()
    assert texts and all("Beta" in text for text in texts)


@pytest.mark.parametrize(
    "route,final",
    [
        ("/attention", "main h1"),
        ("/projects?view=list", "main h1"),
        ("/hosts?view=kanban", "main h1"),
        ("/projects/1", "[data-page-frame] nav[aria-label=Breadcrumb]"),
    ],
)
def test_a_hard_load_has_its_final_frame_at_once_and_no_layout_shift(
    page, live_server, ui_world, route, final
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    if route == "/projects/1":  # the first project's own address
        page.goto(f"{live_server.url}/projects?view=list")
        settled(page)
        route = page.get_by_role("grid").get_by_role("link").first.get_attribute("href")
    page.add_init_script(
        """window.__cls = 0; new PerformanceObserver((l) => { for (const e of l.getEntries())
        if (!e.hadRecentInput) window.__cls += e.value; })
        .observe({type: 'layout-shift', buffered: true});"""
    )
    held: list[Route] = []
    page.route(DATA, lambda r: held.append(r))
    page.goto(f"{live_server.url}{route}", wait_until="commit")
    page.wait_for_selector("[data-page-frame]")
    page.wait_for_timeout(600)
    first = box(page, final)
    assert first is not None
    for r in held:
        r.continue_()
    page.unroute(DATA)
    settled(page)
    page.wait_for_timeout(600)
    # A crumb's text changes ("Details" to the record's name), so its width may; its place may not.
    assert (lambda b: b[:2] + b[3:])(box(page, final)) == first[:2] + first[3:]
    assert page.evaluate("window.__cls") == 0
