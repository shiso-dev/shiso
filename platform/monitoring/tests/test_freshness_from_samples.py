"""M06-2 (e): a resource is stale after 3 missed sample intervals, counted from the platform's
receive time; with no sample the 45-minute scan rule stays. `freshness()` takes the receive time of
the newest sample as its third argument (assumed: the brief says "an optional argument")."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.configuration.values import settings_value
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as
from base.tests.permission_surface_helpers import principal
from discovery.models import Resource
from discovery.observation import freshness, rescan_stale_after
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_agent, make_host

from .monitoring_helpers import UTC, agent_sample, run_partitions  # noqa: F401

from discovery.tests.discovery_access_helpers import seed_resource  # isort: skip

pytestmark = pytest.mark.django_db


def live_resource(now: datetime, scan_age: timedelta = timedelta(0)) -> Resource:
    host = make_host()
    make_agent(host=host, last_seen=now)
    resource = seed_resource(host, f"age-{uuid.uuid4().hex[:6]}")
    resource.last_seen = now - scan_age
    return resource


def test_the_sample_interval_is_the_setting_and_three_missed_ones_make_a_resource_stale():
    now = timezone.now()
    interval = timedelta(seconds=int(settings_value("fleet.sample_interval_seconds")))
    resource = live_resource(now, scan_age=timedelta(hours=2))  # the scan rule alone says stale
    assert freshness(resource, now, now - 2 * interval) == "fresh"  # two missed: not stale
    assert freshness(resource, now, now - 3 * interval - timedelta(seconds=1)) == "stale"
    assert freshness(resource, now, now - 4 * interval) == "stale"


def test_a_recent_sample_decides_not_the_scan_age():
    now = timezone.now()
    assert freshness(live_resource(now, timedelta(hours=2)), now, now) == "fresh"
    assert freshness(live_resource(now), now, now - timedelta(minutes=10)) == "stale"


def test_a_host_without_samples_keeps_the_forty_five_minute_rule():
    now = timezone.now()
    resource = live_resource(now, scan_age=rescan_stale_after())
    assert freshness(resource, now) == "fresh" and freshness(resource, now, None) == "fresh"
    resource.last_seen -= timedelta(seconds=1)
    assert freshness(resource, now) == "stale" and freshness(resource, now, None) == "stale"


def test_a_host_with_no_heartbeat_is_offline_whatever_its_samples_say():
    now = timezone.now()
    host = make_host()
    make_agent(host=host, last_seen=now - timedelta(hours=1))
    resource = seed_resource(host, "gone-quiet")
    assert freshness(resource, now, now) == "offline"


def environment_freshness(
    world: Any,
    host: Host,
    sample_received_at: datetime,
    agent_claims: datetime,
    scan_age: timedelta,
) -> str:
    env = world.envs["A1-stg"]
    agent, _ = make_agent(host=host)
    resource = seed_resource(host, "db", env)
    resource.kind = "database"
    resource.last_seen = timezone.now() - scan_age
    resource.last_scan.state = "succeeded"
    resource.last_scan.save()
    resource.save()
    run_partitions(sample_received_at)
    agent.on_samples([agent_sample(agent_claims, **{"host.uptime_s": 5})], sample_received_at)
    response = api_as(principal(world)).get(f"/api/v1/models/tenancy.environment/{env.pk}")
    freshness_value: str = response.json()["observation"]["freshness"]
    return freshness_value


def test_an_environment_reads_the_newest_sample_of_its_host(world):
    now = timezone.now()
    assert (
        environment_freshness(world, make_host(), now, now, timedelta(hours=1)) == "fresh"
    )  # the scan says stale


def test_a_sample_whose_agent_clock_is_wrong_does_not_move_the_sample_time(world):
    now = timezone.now()
    ten_minutes_ago = now - timedelta(minutes=10)  # received then; the agent claims it is now+2h
    got = environment_freshness(
        world, make_host(), ten_minutes_ago, now + timedelta(hours=2), timedelta(0)
    )
    assert got == "stale"
