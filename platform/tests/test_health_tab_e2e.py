"""M06-2: the Health tab of an environment and of a server opens on the existing form and shows
the layers and the values (no new page)."""

import re
from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import Page, expect

from base.tests.outbox_helpers import committed
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_agent, make_host
from monitoring import probes
from monitoring.tests.monitoring_helpers import agent_sample, probe_slot, run_partitions
from tests.test_u4a_e2e import authenticate
from tests.test_u4a_e2e import ui_world as ui_world
from tests.test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

# How far a person can scroll past the last thing drawn (the tables only assistive technology
# reads are not drawn).
EMPTY_BELOW = """() => {
  const main = document.querySelector('main');
  const drawn = [...main.querySelectorAll('*')].filter(e => !e.closest('table'))
    .map(e => e.getBoundingClientRect()).filter(r => r.width && r.height).map(r => r.bottom);
  let end = 0;
  for (let e = main; e; e = e.parentElement)
    end = Math.max(end, e.getBoundingClientRect().top + e.scrollHeight - e.scrollTop);
  return end - Math.max(innerHeight, ...drawn);
}"""

RAW = re.compile(r"\bbytes\b|‰|×0\.01|\b\d{1,2}/\d{1,2}/\d{4}\b")
GB = 1024**3


def readable_to_its_end(page: Page) -> None:
    """No raw unit, one form of a date, and nothing to scroll through below the last thing."""
    assert RAW.findall(page.locator("main").inner_text()) == []
    expect(page.locator("main figure").first).to_be_visible()
    page.get_by_text("More values", exact=True).click()
    assert RAW.findall(page.locator("main").inner_text()) == []
    assert page.evaluate(EMPTY_BELOW) < 100


def test_the_health_tab_shows_the_layers_of_an_environment_and_the_values_of_a_server(
    page, live_server, ui_world
):
    env = ui_world["prod"]
    host = make_host(enrolled=True)
    agent, _ = make_agent(host=host)
    seed_resource(host, "odoo", env)
    now = timezone.now()
    run_partitions(now)
    pid = probes.probe_id(env.pk)
    probe_slot(env, pid, 0)
    agent.on_samples(
        [
            agent_sample(
                now - timedelta(seconds=1),
                **{f"{pid}.state": 1, f"{pid}.http_status": 500, f"{pid}.http_ms": 180},
            ),
            agent_sample(
                now - timedelta(seconds=1),
                **{
                    "host.cpu_permille": 120,
                    "host.mem_used_bytes": 9 * GB,
                    "host.mem_total_bytes": 16 * GB,
                    "host.swap_used_bytes": 0,
                    "host.net_in_bps": 0,
                },
            ),
        ],
        now,
    )
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/environments/{env.pk}")
    page.get_by_role("tab", name="Health").click()
    health = page.get_by_role("tabpanel", name="Health")  # the line under the name says it too
    expect(health.get_by_text("Odoo hung")).to_be_visible()
    expect(page.get_by_text("Failing")).to_be_visible()
    readable_to_its_end(page)
    # the values below are the whole server's, and say so
    expect(page.get_by_role("heading", name=f"Its server, {host.name}")).to_be_visible()
    page.get_by_role("heading", name="Its server").get_by_role("link").click()
    expect(page).to_have_url(re.compile(f"/hosts/{host.pk}"))
    page.goto(f"{live_server.url}/hosts/{host.pk}")
    page.get_by_role("tab", name="Health").click()
    expect(page.get_by_text("12%", exact=True).first).to_be_visible()
    expect(page.get_by_text("9 of 16 GB")).to_be_visible()
    readable_to_its_end(page)
