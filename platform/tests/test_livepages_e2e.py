"""Pages that go on by themselves and keep still: a tab change on a slow connection, the health
panel of a server, and the help icons of a table on a phone."""

import time
from typing import Any

import pytest
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import committed
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

# where the message area stood, at every change of it, from now on
WATCH = """() => {
  window.tops = [];
  const look = () => {
    const found = document.querySelector('[data-testid=chatter]')
      || [...document.querySelectorAll('main section')].find(s => /Send message|Log note/.test(s.innerText));
    if (!found) return;
    const top = Math.round(found.getBoundingClientRect().top + scrollY);
    if (tops.at(-1) !== top) tops.push(top);
  };
  look();
  const frame = () => { look(); requestAnimationFrame(frame); };
  requestAnimationFrame(frame);
}"""


def slow(page: Any, part: str, seconds: float) -> None:
    def answer(route: Any) -> None:
        time.sleep(seconds)
        route.continue_()

    page.route(lambda url: part in url, answer)


def test_a_tab_keeps_its_height_until_its_rows_have_come(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("tab-admin"))
    page.set_viewport_size({"width": 1440, "height": 500})
    env = world.envs["A1-stg"]
    for n in range(12):  # the tab that is opened holds more than the one that is left
        make_incident(environment=env, subject=f"down {n}")
    page.goto(f"{live_server.url}/environments/{env.pk}")
    expect(page.locator("main [role=tab]").first).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    before = page.evaluate("scrollY")
    assert before > 100
    page.evaluate(WATCH)
    slow(page, "monitoring.incident", 1.0)
    page.evaluate("""() => [...document.querySelectorAll('main [role=tab]')]
        .find(t => t.innerText.trim() === 'Incidents').click()""")
    page.wait_for_timeout(500)
    assert page.evaluate("scrollY") == before
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert page.evaluate("scrollY") == before
    assert len(page.evaluate("tops")) <= 2, page.evaluate("tops")  # one move at most


def test_the_health_panel_is_there_with_its_servers_page(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("health-admin"))
    make_host("web-1")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{live_server.url}/hosts?view=list")
    expect(page.get_by_role("link", name="web-1")).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.evaluate("""() => {
      window.shifts = 0;
      new PerformanceObserver(l => { for (const e of l.getEntries()) window.shifts += e.value; })
        .observe({type: 'layout-shift'});
    }""")
    page.evaluate(WATCH)
    slow(page, "monitoring/series", 1.0)
    page.get_by_role("link", name="web-1").click()
    expect(page.locator("main [role=tab]").first).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert len(page.evaluate("tops")) == 1, page.evaluate("tops")


def test_a_finger_finds_the_help_of_a_row_and_does_not_open_it(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("finger-admin"))
    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(f"{live_server.url}/environments?view=list")
    button = page.locator("main tbody button[aria-label^='Help:']").first
    expect(button).to_be_visible(timeout=20_000)
    button.scroll_into_view_if_needed()
    hits = button.evaluate("""b => {
      const r = b.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
      return [[11,0],[-11,0],[0,11],[0,-11]].map(([dx,dy]) => b.contains(document.elementFromPoint(x+dx,y+dy)));
    }""")
    assert hits == [True] * 4
    box = button.bounding_box()
    assert box and box["width"] < 20  # the drawing keeps its size
    address = page.url
    page.mouse.click(box["x"] + box["width"] / 2 + 11, box["y"] + box["height"] / 2)
    page.wait_for_timeout(500)
    assert page.url == address
