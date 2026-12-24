"""U3c A: observation precedence, safe shapes and batched list reads."""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal
from base.tracking import track
from discovery.models import Relation
from discovery.observation import freshness, observation, rescan_stale_after
from fleet.agents.models import Agent
from fleet.tests.agents_helpers import make_agent, make_host

from .discovery_access_helpers import seed_resource

pytestmark = pytest.mark.django_db


def test_empty_environment_is_unknown(world):
    response = api_as(principal(world)).get(
        f"/api/v1/models/tenancy.environment/{world.envs['A1-stg'].pk}"
    )
    assert response.status_code == 200
    assert response.json()["observation"] == {
        "observed_at": None,
        "freshness": "unknown",
        "complete": False,
    }


def test_freshness_precedence_and_exact_threshold():
    now = timezone.now()
    host = make_host()
    agent, _ = make_agent(host=host, last_seen=now)
    resource = seed_resource(host, "age")
    resource.last_seen = now - rescan_stale_after()
    assert freshness(resource, now) == "fresh"
    resource.last_seen -= timedelta(microseconds=1)
    assert freshness(resource, now) == "stale"
    resource.last_seen = now
    for change in (
        {"last_seen": None},
        {"last_seen": now - timedelta(minutes=2)},
        {"revoked_at": now},
    ):
        Agent.objects.filter(pk=agent.pk).update(
            last_seen=now,
            revoked_at=None,
            **{k: v for k, v in change.items() if k not in ("last_seen", "revoked_at")},
        )
        Agent.objects.filter(pk=agent.pk).update(**change)
        assert freshness(resource, now) == "offline"
    resource.state = "gone"
    assert freshness(resource, now) == "unknown"


def test_environment_uses_oldest_worst_and_scan_completeness(world):
    env = world.envs["A1-stg"]
    host = make_host()
    make_agent(host=host)
    database = seed_resource(host, "db", env)
    database.kind = "database"
    database.save()
    runtime = seed_resource(host, "runtime")
    runtime.state = "adopted"
    runtime.last_seen -= timedelta(hours=1)
    runtime.last_scan.state = "succeeded"
    runtime.last_scan.probes = {"private.probe": {"status": "refused"}}
    runtime.last_scan.save()
    runtime.save()
    track(runtime, None)
    database.last_scan.state = "succeeded"
    database.last_scan.save()
    Relation.objects.create(
        kind="serves", source=runtime, target=database, basis="test", last_scan=runtime.last_scan
    )
    api = api_as(principal(world))
    data = api.get(f"/api/v1/models/tenancy.environment/{env.pk}").json()["observation"]
    assert data["freshness"] == "stale" and data["complete"] is False
    assert data["observed_at"] == runtime.last_seen.isoformat().replace("+00:00", "Z")
    assert "private" not in str(data) and host.name not in str(data)
    runtime.state = "gone"
    assert observation([database, runtime])["freshness"] == "unknown"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ({"active_state": "active", "main_pid": 123}, "running"),
        ({"state": "exited", "container": "private"}, "stopped"),
        ({"active_state": "failed"}, "failed"),
        ({}, "unknown"),
    ],
)
def test_resource_status_is_typed(raw, expected):
    resource = seed_resource(make_host(), "status")
    resource.status = raw
    resource.save()
    data = api_as(make_admin()).get(f"/api/v1/models/discovery.resource/{resource.pk}").json()
    assert set(data["status"]) == {"state", "summary"}
    assert data["status"]["state"] == expected
    assert set(data["observation"]) == {"observed_at", "freshness", "complete"}


def test_failed_probe_is_incomplete_even_when_fresh():
    host = make_host()
    make_agent(host=host)
    resource = seed_resource(host, "partial")
    resource.last_scan.state = "succeeded"
    resource.last_scan.probes = {"a": {"status": "ok"}}
    assert observation([resource])["complete"] is True
    resource.last_scan.probes["b"] = {"status": "unsupported"}
    assert observation([resource]) == {
        "observed_at": resource.last_seen,
        "freshness": "fresh",
        "complete": False,
    }
