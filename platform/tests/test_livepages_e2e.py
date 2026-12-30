"""Pages that go on by themselves and keep still: a tab change on a slow connection, the health
panel of a server, and the help icons of a table on a phone."""

from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import committed
from fleet.tests.agents_helpers import make_agent, make_host
from monitoring.tests.alerts_helpers import make_incident
from monitoring.tests.monitoring_helpers import agent_sample, run_partitions

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

# where the message area stood, at every change of it, from now on
WATCH = """() => {
  window.tops = [];
  const look = () => {
    const found = document.querySelector('main [class*=chatter]');
    if (!found) return;
    const top = Math.round(found.getBoundingClientRect().top + scrollY);
    if (tops.at(-1) !== top) tops.push(top);
  };
  look();
  const frame = () => { look(); requestAnimationFrame(frame); };
  requestAnimationFrame(frame);
}"""


# how often the message area was moved, from now on
SHIFTS = """() => {
  window.shifts = 0;
  new PerformanceObserver(list => {
    for (const entry of list.getEntries())
      if (entry.sources.some(s => s.node?.parentElement?.closest?.('[class*=chatter]')
          || String(s.node?.className).includes('chatter'))) shifts += 1;
  }).observe({type: 'layout-shift'});
}"""


def hold(page: Any, part: str) -> list[Any]:
    """The reads of `part` get no answer until `release`."""
    held: list[Any] = []
    page.route(lambda url: part in url, lambda route: held.append(route))
    return held


def release(page: Any, held: list[Any]) -> None:
    for route in held:
        route.continue_()
    page.unroute_all()


def wait_for_one(page: Any, held: list[Any]) -> None:
    for _ in range(200):
        if held:
            break
        page.wait_for_timeout(100)
    assert held


def test_a_tab_keeps_its_height_until_its_rows_have_come(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("tab-admin"))
    page.set_viewport_size({"width": 1440, "height": 500})
    env = world.envs["A1-stg"]
    for n in range(12):  # the tab that is opened holds more than the one that is left
        make_incident(environment=env, subject=f"down {n}", state="resolved")
    page.goto(f"{live_server.url}/environments/{env.pk}")
    expect(page.locator("main [role=tab]").first).to_be_visible(timeout=20_000)
    expect(page.locator("main [class*=chatter] button").first).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    before = page.evaluate("scrollY")
    assert before > 100
    height = "document.querySelector('main [role=tablist]').closest('section').offsetHeight"
    kept = page.evaluate(height)
    page.evaluate(WATCH)
    page.evaluate(SHIFTS)
    held = hold(page, "monitoring.incident")
    page.evaluate("""() => [...document.querySelectorAll('main [role=tab]')]
        .find(t => t.innerText.trim() === 'Incidents').click()""")
    page.wait_for_timeout(500)
    assert held and page.evaluate(height) >= kept
    assert page.evaluate("scrollY") == before
    release(page, held)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert page.evaluate("scrollY") == before
    assert len(page.evaluate("tops")) <= 2, page.evaluate("tops")  # one move at most
    assert page.evaluate("shifts") <= 1


def test_the_health_panel_is_there_with_its_servers_page(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("health-admin"))
    host = make_host("web-1", enrolled=True)
    agent, _ = make_agent(host=host)
    agent.last_seen = timezone.now()
    agent.save(update_fields=["last_seen"])
    run_partitions(timezone.now())
    agent.on_samples([agent_sample(timezone.now(), **{"host.cpu_permille": 120})], timezone.now())
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{live_server.url}/hosts?view=list")
    expect(page.get_by_role("link", name="web-1")).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.evaluate(WATCH)
    page.evaluate(SHIFTS)
    held = hold(page, "monitoring/series")
    page.get_by_role("link", name="web-1").click()
    wait_for_one(page, held)  # the charts are asked for
    page.wait_for_timeout(1000)  # and the page waits for them: the list is still there
    expect(page.get_by_role("link", name="web-1")).to_be_visible()
    release(page, held)
    expect(page.locator("main [role=tab]").first).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert len(page.evaluate("tops")) == 1, page.evaluate("tops")
    assert page.evaluate("shifts") == 0


def test_a_finger_finds_the_help_of_a_row_and_does_not_open_it(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("finger-admin"))
    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(f"{live_server.url}/environments?view=list")
    button = page.locator("main tbody button[aria-label^='Help:']").first
    expect(button).to_be_visible(timeout=20_000)
    button.scroll_into_view_if_needed()
    hits = button.evaluate("""b => {
      const r = b.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
      return [[11,0],[-11,0],[0,11],[0,-11]].map(([dx,dy]) =>
        b.contains(document.elementFromPoint(x+dx, y+dy)));
    }""")
    assert hits == [True] * 4
    box = button.bounding_box()
    assert box and box["width"] < 20  # the drawing keeps its size
    address = page.url
    page.mouse.click(box["x"] + box["width"] / 2 + 11, box["y"] + box["height"] / 2)
    page.wait_for_timeout(500)
    assert page.url == address
