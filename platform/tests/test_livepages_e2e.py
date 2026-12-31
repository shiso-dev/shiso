"""Pages that go on by themselves and keep still: a tab change on a slow connection, the health
panel of a server, and the help icons of a table on a phone."""

from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import committed
from fleet.agents.models import Agent
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent, make_host
from fleet.tests.test_u5a import operation_at
from monitoring.tests.alerts_helpers import make_incident
from monitoring.tests.monitoring_helpers import agent_sample, run_partitions
from monitoring.tests.test_environment_status import monitored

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
    page.wait_for_timeout(300)  # and the page waits a moment for them: the list is still there
    expect(page.get_by_role("link", name="web-1")).to_be_visible()
    release(page, held)
    expect(page.locator("main [role=tab]").first).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert len(page.evaluate("tops")) == 1, page.evaluate("tops")
    assert page.evaluate("shifts") == 0


# what a finger hits 11 px beside the middle of each help icon
HITS = """b => {
  const r = b.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
  return [[11,0],[-11,0],[0,11],[0,-11]].filter(([dx,dy]) =>
    !b.contains(document.elementFromPoint(x+dx, y+dy)));
}"""


def test_a_finger_finds_every_help_icon_and_does_not_open_the_row(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("finger-admin"))
    page.set_viewport_size({"width": 390, "height": 800})
    env = world.envs["A1-stg"]
    make_incident(environment=env, subject="down")
    for address in ("/environments?view=list", "/projects?view=list", f"/environments/{env.pk}"):
        page.goto(f"{live_server.url}{address}")
        icons = page.locator("main button[aria-label^='Help:']:visible")
        expect(icons.first).to_be_visible(timeout=20_000)
        page.wait_for_load_state("networkidle")
        missed = []
        for button in icons.all():
            button.evaluate("b => b.scrollIntoView({block: 'center'})")
            if sides := button.evaluate(HITS):
                missed.append((button.get_attribute("aria-label"), sides))
        assert not missed, (address, missed[:5])
    page.goto(f"{live_server.url}/environments?view=list")
    button = page.locator("main tbody button[aria-label^='Help:']:visible").first
    expect(button).to_be_visible(timeout=20_000)
    box = button.locator("svg").bounding_box()
    assert box and box["width"] < 20  # the drawing keeps its size
    address = page.url
    page.mouse.click(box["x"] + box["width"] / 2 + 11, box["y"] + box["height"] / 2)
    page.wait_for_timeout(500)
    assert page.url == address


def test_the_summary_follows_its_latest_operation(page, live_server, world):  # noqa: F811
    admin = make_admin("summary-admin")
    env = world.envs["A1-stg"]
    operation = operation_at(admin, env, timezone.now().isoformat(), 1)
    Operation.objects.filter(pk=operation).update(state="queued", status="Queued")
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/environments/{env.pk}")
    latest = page.locator("main dt:text-is('Latest operation') + dd")
    expect(latest).to_contain_text("Queued", timeout=20_000)
    Operation.objects.filter(pk=operation).update(state="succeeded", status="Succeeded")
    expect(latest).to_contain_text("Succeeded", timeout=25_000)


# the height of every chart card, and where the message area stands, at every frame from now on
FRAMES = """() => {
  window.heights = new Set(); window.tops = [];
  const frame = () => {
    for (const card of document.querySelectorAll('main [class*=charts] > [class*=card]'))
      heights.add(Math.round(card.getBoundingClientRect().height));
    const found = document.querySelector('main [class*=chatter]');
    const top = found && Math.round(found.getBoundingClientRect().top + scrollY);
    if (found && tops.at(-1) !== top) tops.push(top);
    requestAnimationFrame(frame);
  };
  frame();
}"""


@pytest.mark.parametrize("width", [390, 1440])
def test_the_charts_of_an_environment_keep_their_size(page, live_server, world, width):  # noqa: F811
    authenticate(page, live_server, make_admin(f"charts-admin-{width}"))
    env = world.envs["A1-stg"]
    monitored(env, {"state": 1, "http_status": 200, "latency_ms": 40})
    readings = {"host.cpu_permille": 120, "host.disk_used_bytes": 5, "host.disk_total_bytes": 9}
    Agent.objects.get().on_samples([agent_sample(timezone.now(), **readings)], timezone.now())
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/environments/{env.pk}")
    expect(page.locator("main [class*=chatter] button").first).to_be_visible(timeout=20_000)
    page.wait_for_load_state("networkidle")
    page.evaluate(FRAMES)
    held = hold(page, "monitoring/series")
    page.get_by_role("tab", name="Health").click()
    wait_for_one(page, held)
    page.wait_for_timeout(500)
    release(page, held)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(300)
    assert len(page.evaluate("tops")) <= 2, page.evaluate("tops")  # one move at most
    assert len(page.evaluate("[...heights]")) == 1, page.evaluate("[...heights]")
    held = hold(page, "monitoring/series")
    page.get_by_role("button", name="7d").click()
    wait_for_one(page, held)
    page.wait_for_timeout(300)
    release(page, held)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(300)
    assert len(page.evaluate("[...heights]")) == 1, page.evaluate("[...heights]")


def test_an_environment_opened_on_health_moves_its_messages_once(page, live_server, world):  # noqa: F811
    authenticate(page, live_server, make_admin("direct-admin"))
    env = world.envs["A1-stg"]
    monitored(env, {"state": 1, "http_status": 200, "latency_ms": 40})
    readings = {"host.cpu_permille": 120, "host.disk_used_bytes": 5, "host.disk_total_bytes": 9}
    Agent.objects.get().on_samples([agent_sample(timezone.now(), **readings)], timezone.now())
    page.set_viewport_size({"width": 1440, "height": 900})
    page.add_init_script(f"addEventListener('DOMContentLoaded', {FRAMES})")
    held = hold(page, "monitoring/series")
    page.goto(f"{live_server.url}/environments/{env.pk}#tab=health_tab")
    wait_for_one(page, held)
    page.wait_for_timeout(1500)
    release(page, held)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(300)
    assert len(page.evaluate("tops")) <= 2, page.evaluate("tops")
    assert len(page.evaluate("[...heights]")) == 1, page.evaluate("[...heights]")
