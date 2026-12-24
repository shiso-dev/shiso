"""What the Health tab says to a person: a state, the newest values as shares and sizes, and for a
server that is not heard from one sentence what to do instead of old numbers."""

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts.models import User
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from discovery.models import Resource
from fleet.agents.models import Agent, Host
from fleet.tests.agents_helpers import make_agent, make_host
from monitoring import probes
from monitoring.models import AlertRule
from monitoring.tests.monitoring_helpers import agent_sample, probe_slot, run_partitions
from workflows.tests.service_control_helpers import make_runtime

pytestmark = pytest.mark.django_db
GB = 1024**3
VALUES = {
    "host.cpu_permille": 124, "host.mem_used_bytes": 10 * GB, "host.mem_total_bytes": 16 * GB,
    "host.disk_used_bytes": 100 * GB, "host.disk_total_bytes": 200 * GB, "host.uptime_s": 86400,
}  # fmt: skip


def boss() -> Any:
    return User.objects.filter(username="boss").first() or make_admin()


def health(host: Any) -> dict[str, Any]:
    r = api_as(boss()).get(f"/api/v1/models/agents.host/{host.pk}")
    found: dict[str, Any] = r.json()["health"]
    return found


def tiles(got: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {t["key"]: t for t in got["tiles"]}


@pytest.fixture
def server() -> Any:
    """A server that sent VALUES just now, or whatever a test says instead."""
    host = make_host(enrolled=True)
    agent, _ = make_agent(host=host)

    def send(ago: timedelta = timedelta(0), **values: int) -> Any:
        now = timezone.now() - ago
        run_partitions(now)
        agent.on_samples([agent_sample(now, **{**VALUES, **values})], now)
        return host

    return send


def test_a_server_that_is_heard_from_shows_four_values_a_person_can_read(server):
    got = health(server())
    assert (got["look"]["label"], got["look"]["tone"]) == ("Online", "success")
    assert got["status_label"] == "Online" and got["advice"] == ""
    assert got["agent"]["version"] == "0.1.0"
    shown = tiles(got)
    assert list(shown) == ["cpu", "memory", "disk", "uptime"]
    assert shown["cpu"]["percent"] == pytest.approx(12.4)
    assert shown["memory"]["percent"] == pytest.approx(62.5, abs=0.01)
    assert shown["memory"]["used"] == pytest.approx(10 * GB, rel=0.001)
    assert shown["memory"]["total"] == pytest.approx(16 * GB, rel=0.001)
    assert shown["disk"]["percent"] == pytest.approx(50, abs=0.01)
    since = timezone.now() - timedelta(days=1)
    assert shown["uptime"]["since"][:13] == since.isoformat()[:13]
    assert not any("tone" in t for t in shown.values())
    assert len(got["charts"]) == 2


def test_a_bar_takes_the_limit_of_the_alert_rule_as_it_stands(server):
    nearly_full = {"host.disk_used_bytes": 184 * GB, "host.cpu_permille": 990}
    host = server(**nearly_full)
    disk = tiles(health(host))["disk"]
    assert (disk["tone"], disk["limit"]) == ("warning", "above 85 %")
    assert "tone" not in tiles(health(host))["cpu"]  # no rule judges it, so no limit is made up
    AlertRule.objects.filter(metric="host.disk_used_percent").update(severity="critical")
    assert tiles(health(host))["disk"]["tone"] == "danger"
    AlertRule.objects.filter(metric="host.disk_used_percent").update(threshold=95)
    assert "tone" not in tiles(health(host))["disk"]


def test_a_value_that_was_not_measured_has_no_tile(server):
    got = health(server(**{"host.mem_total_bytes": 0}))
    assert list(tiles(got)) == ["cpu", "disk", "uptime"]


def test_a_server_that_is_silent_shows_no_old_numbers(server):
    host = server(ago=timedelta(hours=2))
    Agent.objects.filter(host=host).update(last_seen=timezone.now() - timedelta(hours=2))
    got = health(host)
    assert got["look"]["label"] == "Offline"
    assert got["tiles"] == got["charts"] == []
    assert got["agent"]["last_seen"] and "shiso-agent" in got["advice"]


def test_a_server_that_never_connected_says_how_to_connect_it():
    got = health(make_host())
    assert got["look"]["label"] == "Waiting to enrol"
    assert got["agent"]["last_seen"] is None and got["tiles"] == got["charts"] == []
    assert got["advice"].startswith("This server has never connected.")


def test_an_agent_that_is_there_and_measures_nothing_is_said_so(server):
    got = health(server(ago=timedelta(hours=2)))
    assert got["look"]["label"] == "Online" and got["tiles"] == []
    assert "No new readings" in got["advice"]


def test_a_revoked_server_reads_revoked(server):
    host = server()
    Agent.objects.filter(host=host).update(revoked_at=timezone.now())
    type(host).objects.filter(pk=host.pk).update(state="revoked", revoked_at=timezone.now())
    got = health(host)
    assert got["look"]["label"] == "Revoked"
    assert got["tiles"] == got["charts"] == [] and "add it again" in got["advice"]


def test_an_environment_shows_the_values_of_its_server_and_a_look(server, world):
    env = world.envs["A1-stg"]
    host = server()
    make_runtime(host, "a.service", [env])
    pid = probes.probe_id(env.pk)
    probe_slot(env, pid, 0)
    agent = Agent.objects.get(host=host)
    now = timezone.now()
    agent.on_samples([agent_sample(now, **{f"{pid}.state": 1, f"{pid}.http_status": 200})], now)

    def read() -> dict[str, Any]:
        r = api_as(boss()).get(f"/api/v1/models/tenancy.environment/{env.pk}")
        found: dict[str, Any] = r.json()["health"]
        return found

    got = read()
    assert got["look"] == {"label": "Healthy", "tone": "success", "icon": "check"}
    assert list(tiles(got)) == ["cpu", "memory", "disk", "uptime"] and len(got["charts"]) == 1
    Agent.objects.update(last_seen=now - timedelta(days=3))
    gone = read()
    assert gone["tiles"] == gone["charts"] == [] and gone["advice"]
    Resource.objects.all().update(state="gone")  # it runs nowhere that is known
    assert read()["advice"] == ""


def test_ten_servers_cost_as_many_queries_as_one(server, django_assert_num_queries):
    from monitoring.health import for_hosts

    host = server()
    others = []
    for _ in range(9):
        other = make_host(enrolled=True)
        agent, _ = make_agent(host=other)
        agent.on_samples([agent_sample(timezone.now(), **VALUES)], timezone.now())
        others.append(other.pk)

    def hosts(pks: list[int]) -> list[Host]:  # as the list of servers loads them
        return list(Host.objects.filter(pk__in=pks).prefetch_related("agents"))

    with CaptureQueriesContext(connection) as one:
        for_hosts(hosts([host.pk]))
    with django_assert_num_queries(len(one)):
        assert all(h["tiles"] for h in for_hosts(hosts([host.pk, *others])).values())
