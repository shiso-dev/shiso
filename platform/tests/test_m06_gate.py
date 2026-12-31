"""The exit of monitoring and service control, one test for each line of it. An expired
certificate is not among them yet: it waits for the certificate alerts (certalert)."""

# ruff: noqa: F811
import json
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from fleet.agents.models import Agent
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from monitoring import health
from monitoring.ingest import environment_uuid
from monitoring.models.metric import SubjectKind
from monitoring.tests.alerts_helpers import (
    array,
    incidents,
    monitored,
    put_row,
    tick,
)
from monitoring.tests.channel_helpers import make_incident, mod
from monitoring.tests.monitoring_helpers import probe_position
from monitoring.tests.test_delivery_retry import deliveries
from monitoring.tests.test_delivery_retry import setup as setup  # noqa: F401
from monitoring.tests.test_environment_status import rows
from monitoring.tests.test_environment_worst import disk_full
from workflows.tests.service_control_helpers import host, make_runtime, verb_op
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db


def sample(env: Any, **values: int) -> None:
    """A sample that arrives now: health judges against the real clock."""
    cells = array({probe_position(0, name): value for name, value in values.items()})
    put_row(SubjectKind.ENVIRONMENT, environment_uuid(env.pk), timezone.now(), cells)


def judged(env: Any) -> health.Judged:
    return health.judged([env], timezone.now())[env.pk]


def test_a_stopped_service_a_hung_one_a_silent_agent_and_a_full_disk_are_told_apart(
    world: Any,
) -> None:
    env = monitored(world)
    server = host()
    agent, _ = make_agent(host=server)
    make_runtime(server, "odoo.service", [env])
    seen = {}
    for name, values in {"stopped": {"state": 0}, "hung": {"state": 1, "http_status": 0}}.items():
        sample(env, **values)
        seen[name] = judged(env).status
    Agent.objects.filter(pk=agent.pk).update(last_seen=timezone.now() - timedelta(hours=1))
    seen["silent"] = judged(env).status
    assert seen == {"stopped": "service_stopped", "hung": "odoo_hung", "silent": "agent_gone"}
    disk_full(world.envs["A1-prod"])
    row = rows(make_admin("reader"))["A1-prod"]
    assert "disk" in json.dumps([row["problem"], row["health_status"]]).lower()


def test_three_failures_make_one_incident_and_recovery_closes_it(world: Any) -> None:
    env = monitored(world)
    for i in range(5):
        tick(env, i, {"state": 0})
    found = incidents(environment=env, rule__event_type="service_down")
    assert found.count() == 1
    assert found.get().state != "recovered"
    for i in range(5, 12):
        tick(env, i, {"state": 1, "http_status": 200})
    assert found.count() == 1
    assert found.get().state == "recovered"


def test_a_change_to_a_shared_service_takes_the_full_list_of_who_it_serves(world: Any) -> None:
    server = host()
    make_agent(host=server)
    envs = [world.envs["A1-stg"], world.envs["B1-stg"]]
    make_runtime(server, "odoo-shared.service", envs)
    boss = make_admin("boss")
    with pytest.raises(ValidationError, match="Affected: A1 / A1-stg.*B1 / B1-stg"):
        verb_op(boss, "restart", [env_target(envs[0])])
    assert not Operation.objects.filter(action_type="core.service.restart").exists()


def test_a_restart_on_production_needs_an_approval(world: Any) -> None:
    server = host()
    make_agent(host=server)
    make_runtime(server, "odoo.service", [world.envs["A1-prod"]])
    op = verb_op(make_admin(), "restart", [env_target(world.envs["A1-prod"])])
    assert op.state == Operation.State.WAITING_FOR_APPROVAL


def test_a_notification_that_failed_is_seen(setup: Any) -> None:
    _, state, env, _, channel = setup
    state["fail"] = True
    mod("dispatch").dispatch(make_incident(env), "opened")
    mod("delivery").send_due(now=timezone.now())
    assert {row.state for row in deliveries(channel)} == {"failed"}
    response = api_as(make_admin("reader")).get("/api/v1/models/monitoring.delivery/")
    assert response.status_code == 200, response.content
    assert "chat said no" in json.dumps(response.json())
