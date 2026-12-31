"""A scan always comes to an end: with answers that cannot be read, and without a scan row."""

import uuid
from typing import Any

import pytest
from django.db import OperationalError

from base.tests.discovery_workflow_helpers import outputs
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from discovery import scans
from discovery.models import Scan
from fleet.agents import protocol
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.operations import services
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent, make_task
from workflows import activities, discovery_activities
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State
UNREAD = "The answers of the server could not be read."


@pytest.fixture
def scan_of() -> Any:
    ensure_roles()
    admin, (agent, _) = make_admin(), make_agent()

    def make() -> Operation:
        operation, _ = services.create_operation(
            admin, action_type="host.discover", action_version=1, arguments={},
            targets=[{"type": "host", "id": agent.host_id}], idempotency_key=uuid.uuid4().hex,
        )  # fmt: skip
        return operation

    return agent, make


def answered(agent: Any, operation: Operation, answers: dict[str, Any]) -> None:
    for n, (task_type, output) in enumerate(answers.items()):
        schema = f"discover-{task_type.removeprefix('discover.').replace('_', '-')}-output.json"
        assert protocol.schema_problem(schema, output) == ""  # the agent may send this
        task = make_task(agent, type=task_type, operation=operation, step_id=f"s{n}", args={})
        AgentTaskResult.objects.create(
            task=task, state=AgentTask.State.SUCCEEDED, output=output, journal_seq=n,
            fence=AgentTaskResult.Fence.CURRENT,
        )  # fmt: skip


def odd_ports() -> dict[str, Any]:
    answers = outputs()
    for container in answers["discover.compose"]["containers"]["items"]:
        container["ports"] = ["x"]
    return answers


def filestore_without_database() -> dict[str, Any]:
    answers = outputs()
    for config in answers["discover.odoo_files"]["configs"]["items"]:
        config["filestores"] = {"count": 1, "items": [{"path": "/x"}], "truncated": False}
    return answers


def state(operation: Operation) -> str:
    operation.refresh_from_db()
    return str(operation.state)


@pytest.mark.parametrize("answers", [odd_ports, filestore_without_database])
def test_answers_that_cannot_be_read_end_the_scan_at_the_first_try(scan_of, answers):
    agent, make = scan_of
    operation = make()
    discovery_activities.begin_scan(str(operation.pk))
    answered(agent, operation, answers())
    assert discovery_activities.close_scan(str(operation.pk), "") == "failed"
    scan = Scan.objects.get(operation=operation)
    assert (scan.state, scan.reason) == ("failed", UNREAD)
    activities.finish(str(operation.pk), "failed", "the scan could not be recorded")
    assert state(operation) == S.FAILED


def test_a_database_that_is_away_is_tried_again(scan_of, monkeypatch):
    agent, make = scan_of
    operation = make()
    discovery_activities.begin_scan(str(operation.pk))
    answered(agent, operation, outputs())

    def away(*args: Any) -> None:
        raise OperationalError("away")

    monkeypatch.setattr(scans, "ingest", away)
    with pytest.raises(OperationalError):
        discovery_activities.close_scan(str(operation.pk), "")
    assert Scan.objects.get(operation=operation).state == "running"


def test_a_scan_that_never_began_ends_and_the_server_can_be_scanned_again(scan_of):
    _, make = scan_of
    operation = make()
    assert discovery_activities.close_scan(str(operation.pk), "database is away") == "failed"
    activities.finish(str(operation.pk), "unsure", "database is away")
    assert state(operation) == S.FAILED
    assert make().state == S.QUEUED
