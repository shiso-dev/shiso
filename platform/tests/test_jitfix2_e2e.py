"""Packet JITFIX-2 in the built browser app: the record form header as Odoo draws it, and the
stable first frame on the pages reached through a parent menu item and on Attention."""

import re

import pytest
from playwright.sync_api import Route

from base.tests.outbox_helpers import committed
from fleet.agents.models import Host

from .test_jitfix_e2e import BAR, DATA
from .test_jitter_e2e import box, open_page
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5r2a_e2e import look
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

LISTS = {
    "project": "/projects?view=list",
    "client": "/clients?view=list",
    "environment": "/environments?view=list",
    "operation": "/operations?view=list",
    "person": "/access",
    "role": "/roles?view=list",
    "server": "/hosts?view=list",
}
ROWS = """(sel) => {
  const r = (e) => {
    const b = e.getBoundingClientRect();
    return {x: b.x, y: b.y, r: b.right, b: b.bottom, h: b.height};
  };
  const q = (s) => document.querySelector(s);
  const frame = q('[data-page-frame]');
  const nav = frame.querySelector('nav[aria-label=Breadcrumb]');
  const current = nav.querySelector('span[aria-current]');
  const link = nav.querySelector('a');
  const gear = nav.querySelector('button');
  const create = frame.querySelector('[id=record-create] button');
  const buttons = frame.querySelector('[id=record-buttons] button, [id=record-buttons] a');
  const pager = frame.querySelector('[id=record-pager]');
  return {nav: r(nav), current: r(current), link: link && r(link), gear: gear && r(gear),
          create: create && r(create), buttons: buttons && r(buttons),
          pager: pager && pager.children.length ? r(pager) : null};
}"""


@pytest.fixture
def world(ui_world, db):
    Host.objects.create(
        name="muscat-1", location="Muscat", created_by=ui_world["users"]["administrator"]
    )
    return ui_world


@pytest.mark.parametrize("kind", LISTS)
def test_a_record_form_header_is_one_breadcrumb_line_with_the_pager_over_the_buttons(
    page, live_server, world, kind
):
    open_page(page, live_server, world, LISTS[kind])
    page.get_by_role("grid").get_by_role("link").first.click()
    page.wait_for_url(re.compile(r"/[a-z-]+/[^/?]+(\?.*)?$"))
    settled(page)
    page.wait_for_selector("[data-page-frame] nav[aria-label=Breadcrumb] [aria-current]")
    row = page.evaluate(ROWS, "")
    nav = row["nav"]
    assert nav["h"] <= 36, "the breadcrumb is one line"
    if row["link"]:  # every earlier step is a link, on the same line as the record's name
        assert (
            abs(
                row["link"]["y"]
                + row["link"]["h"] / 2
                - (row["current"]["y"] + row["current"]["h"] / 2)
            )
            <= 3
        )
        assert row["link"]["r"] <= row["current"]["x"]
    if row["gear"]:
        assert row["gear"]["x"] >= row["current"]["r"] - 1
    if row["create"]:  # New comes first, then the breadcrumb
        assert row["create"]["r"] <= nav["x"] + 1
        assert abs(row["create"]["y"] - nav["y"]) <= 12
    if row["buttons"]:
        assert row["buttons"]["y"] >= nav["b"] - 1, "Edit and the actions are on the second row"
    if row["pager"]:  # the pager is on the breadcrumb row, at the right, as in Odoo
        assert abs(row["pager"]["y"] - nav["y"]) < 20
        assert row["pager"]["r"] >= nav["r"]
        assert row["pager"]["x"] > nav["x"] + 200
    if kind == "client":  # two clients: opened from the list, there is a pager
        assert row["pager"] is not None


def held_load(page, live_server, world, route: str):
    authenticate(page, live_server, world["users"]["administrator"])
    look(page, "light", 1280)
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
    return held


@pytest.mark.parametrize(
    "route,title",
    [("/clients", "Clients"), ("/environments", "Environments"), ("/attention", "Attention")],
)
def test_a_parent_menu_page_and_attention_have_their_final_frame_at_once(
    page, live_server, world, route, title
):
    held = held_load(page, live_server, world, route)
    assert page.locator("main h1").all_text_contents() == [title]
    assert page.locator("[data-page-frame] [data-bar-host][data-ghost]").count() == 1
    assert page.locator("main [class*=firstCard]").count() == 1
    first = box(page, "main h1")
    bar = box(page, "[data-page-frame] [data-bar-host]")
    for r in held:
        r.continue_()
    page.unroute(DATA)
    settled(page)
    page.wait_for_timeout(600)
    assert box(page, "main h1")[:2] == first[:2]
    assert box(page, BAR)[1] == bar[1]
    assert page.evaluate("window.__cls") == 0


def test_operations_shows_no_new_and_keeps_no_gap_for_it(page, live_server, world):
    open_page(page, live_server, world, "/operations?view=list")
    assert page.get_by_role("button", name=re.compile("^New")).count() == 0
    assert box(page, "main h1")[0] == box(page, "[data-page-frame]")[0]
