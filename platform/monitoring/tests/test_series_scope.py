# ruff: noqa: E501
"""M06-2 (f): the series endpoint. `subject=environment:<pk>`, `metric=<probe id>.<metric>`,
`range=6h|24h|7d|90d`; the answer is `{"points": [{"at", "value"}]}` with null (or no point) for a
gap. These spellings are the test author's reading of the brief (see monitoring_helpers)."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.permission_surface_helpers import principal
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_agent

from .monitoring_helpers import (
    AVERAGE,
    RAW,
    agent_sample,
    probe_position,
    probe_slot,
    query,
    rows,
    run_partitions,
    series_points,
    series_url,
)  # fmt: skip

pytestmark = pytest.mark.django_db

METRIC = "web1.http_ms"


def seed(world: Any, env_key: str = "A1-stg", minutes: tuple[int, ...] = (30, 10)) -> Environment:
    env: Environment = world.envs[env_key]
    agent, _ = make_agent()
    seed_resource(agent.host, "web", env)
    probe_slot(env, "web1", 0)
    now = timezone.now()
    run_partitions(now)
    for ago, value in zip(minutes, (30, 50), strict=False):
        when = now - timedelta(minutes=ago)
        run_partitions(when)
        agent.on_samples([agent_sample(when, **{"web1.http_ms": value})], when)
    return env


def test_a_person_with_access_reads_the_series_and_gaps_are_gaps_not_zeros(world):
    env = seed(world)
    response = api_as(principal(world)).get(series_url(env, METRIC, "6h"))
    assert response.status_code == 200, response.content
    values = [p["value"] for p in series_points(response)]
    assert {v for v in values if v is not None} == {30, 50}
    assert 0 not in values  # the minutes between the two samples are not zero
    assert len(values) <= 300


def test_a_person_without_access_to_the_environment_cannot_read_its_series(world):
    env = seed(world)
    assert api_as(principal(world)).get(series_url(env, METRIC, "6h")).status_code == 200
    assert api_as(make_user("nobody")).get(series_url(env, METRIC, "6h")).status_code in (403, 404)
    assert APIClient().get(series_url(env, METRIC, "6h")).status_code in (401, 403)


def test_two_clients_cannot_read_each_others_series(world):
    env_a, env_b = seed(world, "A1-stg"), world.envs["B1-stg"]
    other_agent, _ = make_agent()
    seed_resource(other_agent.host, "web-b", env_b)
    probe_slot(env_b, "web1", 0)
    now = timezone.now()
    other_agent.on_samples([agent_sample(now, **{"web1.http_ms": 77})], now)
    a_user = principal(world)  # a grant on client A only
    assert api_as(a_user).get(series_url(env_a, METRIC, "6h")).status_code == 200
    denied = api_as(a_user).get(series_url(env_b, METRIC, "6h"))
    assert denied.status_code in (403, 404) and b"77" not in denied.content


def test_a_90_day_answer_has_at_most_300_points(world):
    env = seed(world)
    row = rows()[0]
    kind, subject = row["subject_kind"], row["subject_id"]
    run_partitions(timezone.now() - timedelta(days=40))
    run_partitions(timezone.now() - timedelta(days=10))
    pos = probe_position(0, "http_ms")
    array = "ARRAY[" + ",".join(["NULL"] * pos + ["120"]) + "]::real[]"
    query(  # a week of per-minute rows and 40 days of five-minute averages, same subject
        f"INSERT INTO {RAW} SELECT %s, %s, t, t, 1, {array} FROM generate_series("
        "date_trunc('minute', now()) - interval '2 days', date_trunc('minute', now()) - interval '2 hours', "
        "interval '1 minute') t ON CONFLICT DO NOTHING",
        kind, subject,
    )  # fmt: skip
    query(
        f"INSERT INTO {AVERAGE} SELECT %s, %s, t, 1, {array}, {array}, {array}, "
        "ARRAY[" + ",".join(["0"] * pos + ["1"]) + "]::smallint[] FROM generate_series("
        "date_trunc('hour', now()) - interval '40 days', date_trunc('hour', now()) - interval '9 days', "
        "interval '5 minutes') t ON CONFLICT DO NOTHING",
        kind, subject,
    )  # fmt: skip
    response = api_as(principal(world)).get(series_url(env, METRIC, "90d"))
    assert response.status_code == 200, response.content
    points = series_points(response)
    assert 0 < len(points) <= 300
