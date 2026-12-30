"""List cells, form columns, the phone list and the dark module page, measured in a real browser."""

from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.mail_server.models import MailServer
from base.modules.models import Module
from base.tenancy.models import Client
from base.tests.outbox_helpers import committed
from base.view_engine.declarations import Field, Group, Tab, walk
from base.view_engine.menu import declared_groups
from base.view_engine.registry import declarations
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident, mod

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5r2a_e2e import look
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

LONG = (
    "Acme International Trading and Distribution Company of the Northern Region "
    "and the Southern Islands Holding Group Limited"
)
LISTS = [
    "/projects?view=list",
    "/clients?view=list",
    "/environments?view=list",
    "/hosts?view=list",
    "/operations",
    "/incidents",
    "/mail-servers",
    "/delivery-log",
    "/discovery?view=list",
]

# Every fault of one list on one screen, as sentences.
CELLS = """() => {
  const faults = [];
  const frame = document.querySelector("main [role=region][tabindex='0']");
  const edge = frame.getBoundingClientRect();
  const phone = innerWidth <= 640;
  const ink = (el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    return range.getBoundingClientRect();
  };
  const texts = (el) => {
    const found = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode())
      if (node.textContent.trim() && !node.parentElement.closest('.phone-label'))
        found.push(node);
    return found;
  };
  const rectOf = (node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    return range.getBoundingClientRect();
  };
  const rows = [...frame.querySelectorAll('tbody tr')];
  for (const [index, row] of rows.entries()) {
    const centres = [];
    for (const td of row.querySelectorAll('td')) {
      const cell = td.firstElementChild;
      if (!cell) continue;
      const column = td.dataset.column ?? 'box';
      const limit = Math.min(cell.getBoundingClientRect().right, edge.right) + 1;
      for (const node of texts(cell)) {
        if (rectOf(node).right <= limit) continue;
        let holder = node.parentElement, dots = false;
        for (; holder && holder !== td; holder = holder.parentElement) {
          const style = getComputedStyle(holder);
          if (style.textOverflow === 'ellipsis' && style.overflowX === 'hidden' &&
              !style.display.includes('flex') &&
              holder.getBoundingClientRect().right <= limit) { dots = true; break; }
        }
        if (!dots) faults.push(`row ${index} ${column}: cut without dots: ${node.textContent}`);
        else if (cell.dispatchEvent(new PointerEvent('pointerover', {bubbles: true})) &&
                 !td.querySelector('[title]'))
          faults.push(`row ${index} ${column}: cut with no full text: ${node.textContent}`);
      }
      const box = td.querySelector('[class*=checkbox]');
      const badge = cell.querySelector('[data-tone]');
      // the box around all that the cell shows: a name with a small line under it is one block
      const shown = [...(box ? [box] : badge ? [badge] : []).map((e) => e.getBoundingClientRect()),
        ...texts(cell).map(rectOf)].filter((r) => r.height);
      if (shown.length)
        centres.push([column, (Math.min(...shown.map((r) => r.top)) +
          Math.max(...shown.map((r) => r.bottom))) / 2]);
    }
    const ys = centres.map((c) => c[1]);
    if (!phone && ys.length > 1 && Math.max(...ys) - Math.min(...ys) > 1)
      faults.push(`row ${index}: centres differ ${JSON.stringify(centres)}`);
  }
  const heads = [...frame.querySelectorAll('thead th[data-column]')];
  if (!phone && heads.length) {
    const last = heads.at(-1), title = last.querySelector('span');
    const style = getComputedStyle(last);
    const need = ink(title).width + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
    const box = last.getBoundingClientRect();
    if (box.width < need - 1) faults.push(`last column ${box.width} under its heading ${need}`);
    const over = box.right - edge.right;
    if (over > 1) faults.push(`last column ends ${over}px outside`);
    for (const th of heads) {
      const span = th.querySelector('span');
      if (span.scrollWidth > span.clientWidth) faults.push(`heading cut: ${span.textContent}`);
    }
  }
  const options = frame.querySelector('[class*=tableOptions] button');
  if (options) {
    const o = options.getBoundingClientRect();
    const under = [...(phone ? [] : heads.flatMap((th) => texts(th))),
      ...(rows[0] ? texts(rows[0]) : [])].map(rectOf);
    const box = rows[0]?.querySelector('[class*=checkbox]');
    if (box) under.push(box.getBoundingClientRect());
    if (under.some((r) => r.width && r.left < o.right - 1 && r.right > o.left + 1 &&
                   r.top < o.bottom - 1 && r.bottom > o.top + 1))
      faults.push('the column options button lies over text');
  }
  return faults;
}"""


@pytest.fixture
def screens(ui_world):
    prod = ui_world["prod"]
    client = Client.objects.create(name=LONG, slug="layout-long", street="1 Long Road")
    host = make_host("alpha-host-with-a-rather-long-name-for-the-server-list")
    resource = seed_resource(host, "beta-service", prod)
    seed_resource(host, "gamma-service-not-adopted-yet")
    MailServer.objects.get_or_create(
        name="Outgoing",
        defaults={"host": "smtp.example.com", "from_address": "ops@example.com", "port": 1},
    )
    incident = make_incident(environment=prod, subject=f"{LONG}: the service is down again")
    mod("dispatch").dispatch(incident, "opened")
    return ui_world | {"client": client, "host": host, "resource": resource}


def go(
    page: Page,
    live_server: Any,
    screens: dict[str, Any],
    route: str,
    width: int,
    theme: str = "light",
) -> None:
    authenticate(page, live_server, screens["users"]["administrator"])
    look(page, theme, width)
    page.goto(f"{live_server.url}{route}")
    settled(page)
    page.wait_for_load_state("networkidle")


def test_lists_cut_nothing_and_keep_their_row(page, live_server, screens):
    faults = []
    for width in (1800, 1440, 1280, 375):
        for route in LISTS:
            go(page, live_server, screens, route, width)
            expect(page.locator("main tbody tr").first).to_be_visible()
            faults += [f"{width} {route} {fault}" for fault in page.evaluate(CELLS)[:4]]
    # Every other list the menus reach, at the narrower widths.
    routes = [item.route for group in declared_groups() for item in group.items]
    for width in (1280, 375):
        for route in routes:
            if route.startswith("/") and route not in LISTS:
                go(page, live_server, screens, route, width)
                if page.locator("main [role=region][tabindex='0'] tbody td[data-column]").count():
                    faults += [f"{width} {route} {fault}" for fault in page.evaluate(CELLS)[:4]]
    assert not faults, "\n".join(faults)


def test_no_form_has_one_long_group():
    # The incident form's split belongs to the incident screen's own change.
    exempt = {"monitoring.Incident"}
    long = {}
    for model, views in declarations().items():
        if model in exempt or views.form is None:
            continue
        groups = [c for c in views.form.children if type(c) is Group]
        if len(groups) != 1:
            continue
        fields = [n for n in walk(groups[0]) if isinstance(n, Field) and not isinstance(n, Tab)]
        if len(fields) > 5:
            long[model] = len(fields)
    assert not long, long


def test_titles_notice_and_captions(page, live_server, screens):
    faults = []
    for width in (1800, 1440, 1280):
        go(page, live_server, screens, f"/clients/{screens['client'].pk}", width)
        faults += [
            f"{width} {fault}"
            for fault in page.evaluate(
                """() => {
                  const faults = [];
                  const title = document.querySelector('main h1');
                  const lines = Math.round(title.getBoundingClientRect().height /
                    parseFloat(getComputedStyle(title).lineHeight));
                  const range = document.createRange();
                  range.selectNodeContents(title);
                  const widest = Math.max(...[...range.getClientRects()].map((r) => r.width));
                  // what stands beside the title on its line (smart buttons) is not its room
                  const line = title.getBoundingClientRect();
                  const block = title.closest('[data-title-stack]').parentElement;
                  const beside = [...block.parentElement.children].filter((e) => e !== block)
                    .map((e) => e.getBoundingClientRect())
                    .filter((r) => r.left >= line.right && r.top < line.bottom
                      && r.bottom > line.top)
                    .reduce((sum, r) => sum + r.width, 0);
                  const room = title.closest('section').getBoundingClientRect().width - beside;
                  if (lines > 1 && widest < room * 0.8)
                    faults.push(`title wraps at ${widest} of ${room}`);
                  const crumb = document.querySelector('[aria-label=Breadcrumb] [aria-current]');
                  const nav = crumb.closest('[aria-label=Breadcrumb]').parentElement;
                  const panel = crumb.closest('[data-page-frame]').getBoundingClientRect();
                  const used = crumb.parentElement.getBoundingClientRect().right;
                  const after = [...document.querySelectorAll('#record-save, #record-pager')]
                    .map((e) => e.getBoundingClientRect()).filter((r) => r.width);
                  const limit = after.length ? Math.min(...after.map((r) => r.left)) : panel.right;
                  if (crumb.scrollWidth > crumb.clientWidth && limit - used > 48)
                    faults.push(`breadcrumb cut at ${crumb.clientWidth} beside free space`);
                  return faults;
                }"""
            )
        ]
    for width in (1800, 1440, 1280):
        go(page, live_server, screens, f"/environments/{screens['prod'].pk}", width)
        notice = page.get_by_text("Changes to this environment affect live work.")
        a = notice.bounding_box()
        b = page.locator("main [class*=_sheet_]").first.bounding_box()
        if abs(a["x"] - b["x"]) > 1 or abs(a["width"] - b["width"]) > 1:
            faults.append(f"{width} notice {a['x']}+{a['width']} card {b['x']}+{b['width']}")
    go(
        page,
        live_server,
        screens,
        f"/resources/{screens['resource'].pk}#tab=capabilities_tab",
        1440,
    )
    caption = page.locator("main caption").first
    align = caption.evaluate("e => getComputedStyle(e).textAlign")
    if align not in ("start", "left"):
        faults.append(f"caption aligned {align}")
    assert not faults, "\n".join(faults)


def test_the_phone_keeps_the_title_row_and_the_values_line_up(page, live_server, screens):
    faults = []
    go(page, live_server, screens, "/discovery?view=list", 375)
    box = page.locator("main tbody tr [class*=checkbox]").first.bounding_box()
    name = page.locator("main tbody tr a").first.bounding_box()
    assert box and name
    if not name["y"] - box["height"] < box["y"] < name["y"] + name["height"]:
        faults.append(f"the selection box is at {box['y']}, the name at {name['y']}")
    go(page, live_server, screens, f"/clients/{screens['client'].pk}", 375)
    parent = page.locator("[aria-label=Breadcrumb] a").first
    if parent.evaluate("e => e.scrollWidth > e.clientWidth"):
        faults.append("the first breadcrumb name is cut")
    new = page.locator("#record-create button, #record-create a").first.bounding_box()
    assert new and (box := parent.bounding_box())
    if not new["y"] < box["y"] + box["height"] / 2 < new["y"] + new["height"]:
        faults.append(f"New is at {new['y']}, the breadcrumb at {box['y']}")
    for route in ("/projects?view=list", "/clients?view=list", "/hosts?view=list", "/incidents"):
        go(page, live_server, screens, route, 375)
        expect(page.locator("main tbody tr").first).to_be_visible()
        faults += [
            f"{route} {fault}"
            for fault in page.evaluate(
                """() => {
                  const faults = [];
                  const title = document.querySelector('main h1').getBoundingClientRect();
                  for (const id of ['record-buttons', 'record-actions'])
                    for (const button of document.querySelectorAll(`#${id} button`)) {
                      const r = button.getBoundingClientRect();
                      if (r.width && (r.bottom <= title.top || r.top >= title.bottom))
                        faults.push(`${button.textContent || id} is off the title's row`);
                    }
                  const row = document.querySelector('main tbody tr');
                  const starts = [...row.querySelectorAll('td .phone-label')]
                    .filter((l) => l.getBoundingClientRect().width)
                    .map((l) => [l.textContent, Math.round(l.getBoundingClientRect().left)]);
                  if (new Set(starts.map((s) => s[1])).size > 1)
                    faults.push(`values start apart: ${JSON.stringify(starts)}`);
                  return faults;
                }"""
            )
        ]
    assert not faults, "\n".join(faults)


def test_the_dark_module_page_reads(page, live_server, screens):
    pk = Module.objects.get(name="base").pk
    go(page, live_server, screens, f"/modules/{pk}", 1440, "dark")
    frame = page.locator("main iframe")
    expect(frame).to_be_visible()
    page.wait_for_function("() => document.querySelector('main iframe').style.height")
    ratios = page.evaluate(
        """() => {
          const rgb = (v) => v.match(/[\\d.]+/g).map(Number);
          const lum = (c) => c.slice(0, 3).map((v) => v / 255)
            .map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
            .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
          const ratio = (a, b) => {
            const [x, y] = [lum(rgb(a)), lum(rgb(b))].sort((p, q) => q - p);
            return (x + 0.05) / (y + 0.05);
          };
          const frame = document.querySelector('main iframe');
          const doc = frame.contentDocument, view = frame.contentWindow;
          const link = doc.body.appendChild(doc.createElement('a'));
          link.href = '#x'; link.textContent = 'link';
          const solid = (v) => rgb(v)[3] !== 0;
          const own = view.getComputedStyle(doc.body).backgroundColor;
          const ground = solid(own) ? own : getComputedStyle(frame).backgroundColor;
          const found = [...doc.body.querySelectorAll('*')]
            .filter((e) => [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()))
            .map((e) => ratio(view.getComputedStyle(e).color, ground));
          const icon = document.querySelector('main [class*=moduleHeader] img');
          const under = getComputedStyle(icon).backgroundColor;
          return {
            text: Math.min(...found),
            icon: solid(under) ? ratio('rgb(0,0,0)', under) : 0,
          };
        }"""
    )
    assert ratios["text"] >= 4.5 and ratios["icon"] >= 3, ratios


def test_a_resized_column_keeps_its_width(page, live_server, screens):
    go(page, live_server, screens, "/projects?view=list", 1440)
    head = page.locator("main thead th[data-column]").first
    before = head.bounding_box()["width"]
    handle = head.locator("[class*=resizer]").bounding_box()
    y = handle["y"] + handle["height"] / 2
    page.mouse.move(handle["x"] + handle["width"] / 2, y)
    page.mouse.down()
    page.mouse.move(handle["x"] - 80, y, steps=5)
    page.mouse.up()
    after = head.bounding_box()["width"]
    assert after < before - 40
    page.set_viewport_size({"width": 1800, "height": 900})
    page.wait_for_timeout(300)
    assert abs(head.bounding_box()["width"] - after) <= 1
