"""M06-2 (a): one array row per subject per minute, in the right day partition, positions by the
catalogue, NULL for a gap, the first sample of a minute wins."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.agents_helpers import MACHINE_ID
from base.tests.authority_helpers import world as world
from base.tracking import track
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.agents.models import Agent
from fleet.tests.agents_helpers import make_agent

from .monitoring_helpers import (
    NIL,
    RAW,
    UTC,
    agent_sample,
    at,
    bound,
    host_position,
    ms,
    probe_position,
    probe_slot,
    rows,
    run_partitions,
)  # fmt: skip

pytestmark = pytest.mark.django_db

T = datetime(2026, 12, 17, 10, 7, 10, tzinfo=UTC)
MINUTE = T.replace(second=0)


def split(agent: Agent) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    found = rows()
    host = [r for r in found if str(r["subject_id"]) == str(agent.pk)]
    other = [r for r in found if str(r["subject_id"]) != str(agent.pk)]
    return host, other


def test_one_host_sample_and_one_environment_sample_write_two_rows_with_catalogue_positions(world):
    agent, _ = make_agent()
    seed_resource(agent.host, "web", world.envs["A1-stg"])  # the agent's host holds it
    probe_slot(world.envs["A1-stg"], "web1", 0)
    run_partitions(T)
    agent.on_samples(
        [
            agent_sample(T, **{"host.cpu_permille": 120, "host.uptime_s": 5}),
            agent_sample(T, **{"web1.state": 1, "web1.http_ms": 30}),
        ],
        T,
    )
    host, other = split(agent)
    assert (
        len(host) == 1 and len(other) == 1 and host[0]["subject_kind"] != other[0]["subject_kind"]
    )
    for row in (*host, *other):
        assert row["received_at"] == MINUTE and row["layout"] == 1
        assert "FROM ('2026-12-17 00:00:00+00') TO ('2026-12-18 00:00:00+00')" in bound(row["part"])
    v = host[0]["v"]
    wanted = {host_position("cpu_permille"): 120, host_position("uptime_s"): 5}
    for position in range(21):
        assert at(v, position) == wanted.get(position)  # NULL (None) where nothing was measured
    v = other[0]["v"]
    wanted = {probe_position(0, "state"): 1, probe_position(0, "http_ms"): 30}
    for position in range(24):
        assert at(v, position) == wanted.get(position)


def test_a_second_sample_for_the_same_subject_and_minute_does_not_replace_the_first():
    agent, _ = make_agent()
    run_partitions(T)
    agent.on_samples([agent_sample(T, **{"host.cpu_permille": 100})], T)
    later = T + timedelta(seconds=20)
    agent.on_samples([agent_sample(later, **{"host.cpu_permille": 999})], later)
    agent.on_samples(  # and two in one heartbeat collapse to one row, the first winning
        [agent_sample(T, **{"host.load1_centi": 1}), agent_sample(T, **{"host.load1_centi": 2})],
        T,
    )
    (row,) = rows()
    assert at(row["v"], host_position("cpu_permille")) == 100
    assert at(row["v"], host_position("load1_centi")) in (None, 1)


def test_the_next_minute_is_a_new_row():
    agent, _ = make_agent()
    run_partitions(T)
    agent.on_samples([agent_sample(T, **{"host.processes": 1})], T)
    agent.on_samples([agent_sample(T, **{"host.processes": 2})], T + timedelta(minutes=1))
    assert [at(r["v"], host_position("processes")) for r in rows()] == [1, 2]


def test_a_day_without_a_partition_lands_in_the_default_one_and_the_job_says_so():
    agent, _ = make_agent()
    long_ago = datetime(2020, 3, 4, 5, 6, 7, tzinfo=UTC)
    agent.on_samples([agent_sample(long_ago, **{"host.processes": 3})], long_ago)
    (row,) = rows()
    assert bound(row["part"]) == "DEFAULT"
    assert "default" in run_partitions(T).lower()


def test_a_key_the_catalogue_does_not_know_is_dropped_never_stored(world):
    agent, _ = make_agent()
    run_partitions(T)
    agent.on_samples([agent_sample(T, **{"host.processes": 7, "nosuch.state": 9})], T)
    (row,) = rows()
    assert at(row["v"], host_position("processes")) == 7
    assert [x for x in row["v"] if x == 9] == []


def test_the_platform_time_not_the_agent_clock_decides_the_row():
    agent, _ = make_agent()
    run_partitions(T)
    wrong = T + timedelta(hours=3)  # the host's clock is 3 hours ahead
    agent.on_samples([agent_sample(wrong, **{"host.processes": 1})], T)
    (row,) = rows()
    assert row["received_at"] == MINUTE
    assert row["agent_at"] == wrong.replace(second=0)  # kept only to compute the skew


def test_a_heartbeat_stores_its_samples_at_the_platform_minute():
    from .monitoring_helpers import query  # noqa: PLC0415

    agent, client = make_agent()
    run_partitions(timezone.now())
    body = {
        "agent_version": "0.2.0", "machine_id": MACHINE_ID, "protocol": {"min": 1, "max": 1},
        "clock_skew_ms": 0, "unfinished": [],
        "samples": [{"at_ms": ms(timezone.now()), "values": {"host.uptime_s": 5}}],
    }  # fmt: skip
    assert client.post("/agent/v1/heartbeat", body).status_code == 200
    (row,) = rows(RAW, "subject_id = %s", str(agent.pk))
    assert abs((row["received_at"] - timezone.now()).total_seconds()) < 120
    assert query("SELECT count(*) FROM monitoring_sample WHERE subject_id = %s", NIL)[0][0] == 0


def stored_for(env: Any) -> list[dict[str, Any]]:
    from monitoring.ingest import environment_uuid  # noqa: PLC0415

    return rows(RAW, "subject_id = %s", str(environment_uuid(env.pk)))


def test_an_agent_writes_samples_only_for_environments_its_host_holds(world):
    mine, other = world.envs["A1-stg"], world.envs["B1-stg"]
    agent, _ = make_agent()
    stranger, _ = make_agent()
    seed_resource(agent.host, "web", mine)
    seed_resource(stranger.host, "web-b", other)
    probe_slot(mine, "web1", 0)
    probe_slot(other, "web1", 0)
    run_partitions(T)
    agent.on_samples([agent_sample(T, **{"web1.state": 1})], T)
    assert len(stored_for(mine)) == 1 and stored_for(other) == []  # same probe id, own env only


@pytest.mark.parametrize("how", ["none", "unadopted", "moved", "gone", "other_server"])
def test_an_environment_the_agent_does_not_hold_refuses_its_samples(world, how):
    env, elsewhere = world.envs["A1-stg"], world.envs["B1-stg"]
    agent, _ = make_agent()
    probe_slot(env, "web1", 0)
    if how != "none":
        host = make_agent()[0].host if how == "other_server" else agent.host
        resource = seed_resource(host, "web", env)
        if how == "unadopted":
            resource.environment, resource.state = None, "candidate"
        elif how == "moved":
            resource.environment = elsewhere
        elif how == "gone":
            resource.state = "gone"
        resource.save()
        track(resource, None)
    run_partitions(T)
    agent.on_samples([agent_sample(T, **{"web1.state": 1, "web1.http_ms": 30})], T)
    assert stored_for(env) == []
    assert rows() == []  # a refused sample is not stored, not even as another row
