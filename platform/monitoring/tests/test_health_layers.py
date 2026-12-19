"""M06-2 (d), written by the builder (the test author did not write it): the three health layers
and what each failure looks like. A layer with no sample in 3 intervals is unknown, never ok; the
business layer is off unless a probe reports `check_ok`."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from fleet.tests.agents_helpers import make_agent, make_host
from monitoring import health, probes

from .monitoring_helpers import agent_sample, probe_slot, run_partitions

from discovery.tests.discovery_access_helpers import seed_resource  # isort: skip

pytestmark = pytest.mark.django_db


def probe(**values: float | None) -> dict[str, float | None]:
    return values


def test_service_stopped_odoo_hung_and_agent_gone_are_three_different_states():
    running: dict[str, float | None] = {"state": 1, "http_status": 200}
    stopped = health.layer_states([probe(state=0, http_status=0)], True)
    hung = health.layer_states([probe(state=1, http_status=0)], True)
    fine = health.layer_states([running], True)
    assert health.status_of(True, stopped) == "service_stopped"
    assert health.status_of(True, hung) == "odoo_hung"
    assert health.status_of(False, fine) == "agent_gone"  # no heartbeat: the layers do not matter
    assert health.status_of(True, fine) == "healthy"
    assert len({"service_stopped", "odoo_hung", "agent_gone"}) == 3


def test_a_layer_with_no_sample_in_three_intervals_is_unknown_never_ok():
    layers = health.layer_states([probe(state=1, http_status=200, check_ok=1)], False)
    assert layers == {"process": "unknown", "endpoint": "unknown", "business": "unknown"}
    assert health.status_of(True, layers) == "unknown"
    assert health.layer_states([], True)["process"] == "unknown"


def test_the_business_layer_is_off_unless_a_probe_reports_it():
    assert health.layer_states([probe(state=1)], True)["business"] == "off"
    assert health.layer_states([probe(state=1)], False)["business"] == "off"
    assert health.layer_states([probe(state=1, check_ok=0)], True)["business"] == "failed"
    assert health.layer_states([probe(state=1, check_ok=1)], True)["business"] == "ok"


def test_a_tcp_probe_and_an_http_status_both_count_as_the_endpoint():
    assert health.layer_states([probe(tcp_ok=0)], True)["endpoint"] == "failed"
    assert health.layer_states([probe(http_status=503)], True)["endpoint"] == "failed"
    assert health.layer_states([probe(http_status=302, tcp_ok=1)], True)["endpoint"] == "ok"


def environment_health(
    world: Any, values: dict[str, int], *, age: timedelta = timedelta(0)
) -> dict[str, Any]:
    env = world.envs["A1-stg"]
    host = make_host()
    agent, _ = make_agent(host=host)
    seed_resource(host, "odoo", env)
    now = timezone.now()
    run_partitions(now)
    probe_slot(env, probes.probe_id(env.pk), 0)
    agent.on_samples(
        [agent_sample(now, **{f"{probes.probe_id(env.pk)}.{k}": v for k, v in values.items()})],
        now - age,
    )
    url = f"/api/v1/models/tenancy.environment/{env.pk}"
    health: dict[str, Any] = api_as(make_admin()).get(url).json()["health"]
    return health


def test_the_health_field_of_an_environment_reads_the_newest_samples(world):
    got = environment_health(world, {"state": 1, "http_status": 500})
    assert got["status"] == "odoo_hung"
    assert {layer["key"]: layer["state"] for layer in got["layers"]} == {
        "process": "ok",
        "endpoint": "failed",
        "business": "off",
    }
    assert got["agent"]["connected"] is True and got["probe_at"]


def test_an_old_sample_makes_every_layer_unknown(world):
    got = environment_health(world, {"state": 1, "http_status": 200}, age=timedelta(minutes=10))
    assert {layer["state"] for layer in got["layers"]} == {"unknown", "off"}


def test_a_host_with_a_clock_three_hours_ahead_is_flagged_and_still_stored_at_platform_time(world):
    host = make_host()
    agent, _ = make_agent(host=host)
    now = timezone.now()
    run_partitions(now)
    agent.on_samples([agent_sample(now + timedelta(hours=3), **{"host.uptime_s": 5})], now)
    got = api_as(make_admin()).get(f"/api/v1/models/agents.host/{host.pk}").json()["health"]
    assert got["clock_skewed"] is True and got["clock_skew_seconds"] >= 3 * 3600 - 60
    assert [v["key"] for v in got["values"]] == ["host.uptime_s"]


@pytest.mark.parametrize("model", ["tenancy.Environment", "agents.Host"])
def test_the_health_tab_is_in_both_forms(model):
    body = api_as(make_admin()).get(f"/api/v1/views/{model}").content
    assert b"health_tab" in body and b"health_panel" in body
