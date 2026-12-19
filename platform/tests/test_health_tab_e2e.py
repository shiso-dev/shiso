"""M06-2: the Health tab of an environment and of a server opens on the existing form and shows
the layers and the values (no new page)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.outbox_helpers import committed
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_agent, make_host
from monitoring import probes
from monitoring.tests.monitoring_helpers import agent_sample, probe_slot, run_partitions
from tests.test_u4a_e2e import authenticate
from tests.test_u4a_e2e import ui_world as ui_world
from tests.test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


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
                now - timedelta(seconds=1), **{f"{pid}.state": 1, f"{pid}.http_status": 500}
            ),
            agent_sample(now - timedelta(seconds=1), **{"host.cpu_permille": 120}),
        ],
        now,
    )
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/environments/{env.pk}")
    page.get_by_role("tab", name="Health").click()
    expect(page.get_by_text("Odoo hung")).to_be_visible()
    expect(page.get_by_text("Failing")).to_be_visible()
    page.goto(f"{live_server.url}/hosts/{host.pk}")
    page.get_by_role("tab", name="Health").click()
    expect(page.get_by_role("definition").filter(has_text="120 ‰")).to_be_visible()
