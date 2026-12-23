"""M06-1: samples travel with the heartbeat (agent-v1.md section 6.2, schemas sample.json and
heartbeat-response.json). The platform checks them against the same schema as the agent."""

import json
from typing import Any

import pytest
from django.utils import timezone

from base.tests.agents_helpers import MACHINE_ID, PROTOCOL
from fleet.agents import services
from fleet.agents.models import Agent
from fleet.agents.protocol import schema_problem

from .agents_helpers import make_agent

pytestmark = pytest.mark.django_db

SAMPLE_SCHEMA = json.loads((PROTOCOL / "schemas" / "sample.json").read_text())
BASE = {
    "agent_version": "0.2.0", "machine_id": MACHINE_ID, "protocol": {"min": 1, "max": 1},
    "clock_skew_ms": 0, "unfinished": [],
}  # fmt: skip


def sample(**values: Any) -> dict[str, Any]:
    return {"at_ms": 1_792_584_000_000, "values": values or {"host.cpu_permille": 120}}


def beat(samples: list[Any], **extra: Any) -> dict[str, Any]:
    return {**BASE, "samples": samples, **extra}


def test_a_sample_with_known_keys_and_numbers_is_accepted_and_the_reply_carries_the_probe_list():
    agent, client = make_agent()
    response = client.post(
        "/agent/v1/heartbeat", beat([sample(**{"host.uptime_s": 5, "web1.http_ms": 30})], dropped=2)
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["probes"] == [] and 30 <= body["interval_s"] <= 3600


@pytest.mark.parametrize(
    "bad",
    [
        sample(**{"host.hostname": 1}),  # a name that is not on the list
        sample(**{"host.cpu_permille": "12"}),  # a string value
        sample(**{"host.cpu_permille": 1.5}),  # a fraction
        sample(**{"host.cpu_permille": -1}),
        {"at_ms": 1, "values": {}, "extra": 1},
        {"values": {}},
        {"at_ms": 1, "values": {f"p{i}.state": 1 for i in range(31)}},  # 31 values
    ],
)
def test_a_sample_that_breaks_the_schema_is_refused(bad):
    agent, client = make_agent()
    response = client.post("/agent/v1/heartbeat", beat([bad]))
    assert response.status_code == 400, response.content


def test_eleven_samples_are_refused():
    agent, client = make_agent()
    assert client.post("/agent/v1/heartbeat", beat([sample()] * 11)).status_code == 400
    assert client.post("/agent/v1/heartbeat", beat([sample()] * 10)).status_code == 200


def test_samples_reach_on_samples_with_the_agent_and_the_platform_time(monkeypatch):
    seen: list[Any] = []
    monkeypatch.setattr(Agent, "on_samples", lambda *args: seen.append(args))
    agent, client = make_agent()
    client.post("/agent/v1/heartbeat", beat([sample()]))
    assert len(seen) == 1 and seen[0][0].pk == agent.pk and len(seen[0][1]) == 1 and seen[0][2]


def test_a_big_clock_skew_is_counted_and_the_sample_is_still_taken():
    services.sample_counters.clear()
    agent, _ = make_agent()
    now = timezone.now()
    far = {"at_ms": int(now.timestamp() * 1000) - 10 * 60 * 1000, "values": {"host.uptime_s": 1}}
    agent.on_samples([far, sample()], now)
    assert services.sample_counters["samples"] == 2 and services.sample_counters["skewed"] >= 1


def test_the_host_metric_list_is_the_one_in_sample_json():
    assert schema_problem("sample.json", sample(**{"host.cpu_permille": 1})) is None
    assert schema_problem("sample.json", sample(**{"host.nope": 1})) is not None


def test_the_probe_list_of_the_reply_is_checked_against_its_schema():
    ok = {
        "probes": [{"id": "a-1"}],
        "interval_s": 60,
        "server_time_ms": 1,
    }
    assert schema_problem("heartbeat-response.json", ok) is None
    assert schema_problem(
        "heartbeat-response.json", {**ok, "probes": [{"id": "a", "target": "http://x"}]}
    )
    assert schema_problem("heartbeat-response.json", {**ok, "interval_s": 5})
