"""More of restart, start and stop: what the buttons and the operations do in the cases between,
and that a planned stop holds back nothing but the alarms of the process."""

# ruff: noqa: F811
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from base.accounts.models import PersonCapability
from base.configuration import values
from base.configuration.models import Setting
from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from discovery.models import Resource
from fleet.operations import approvals, services
from fleet.operations.models import Operation
from monitoring import planned_stops
from monitoring.tests.alerts_helpers import evaluate_at, incidents, minute, put_platform
from monitoring.tests.test_planned_stops import BAD, Odoo
from tests.test_service_control_ends import nothing_starts
from tests.test_service_requests import RUNS, Team, outcome, page, state
from workflows import activities
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State


@pytest.fixture
def team(world) -> Team:
    return Team(world)


def buttons(user: Any, url: str) -> dict[str, str]:
    found = api_as(user).get(url).json()["actions"]
    return {
        key: found[key].get("reason", "")
        for key in ("restart", "start", "stop", "request_restart", "request_stop")
        if key in found and not found[key].get("hidden")
    }


def env_url(env: Environment) -> str:
    return f"/api/v1/models/tenancy.environment/{env.pk}"


def test_an_operation_from_a_services_page_greys_the_environments_buttons(team):
    admin = make_admin()
    response = team.ask(
        admin,
        targets=[{"type": "host", "id": team.host.pk}],
        arguments={"unit": "odoo-stg.service"},
    )
    assert response.status_code == 202, response.content
    found = buttons(team.person("dev", "developer"), env_url(team.envs["stg"]))
    assert found and set(found.values()) == {"A restart is waiting for approval."}, found


def test_an_uncertain_service_is_controlled_by_an_administrator_from_its_page(team):
    runtime = Resource.objects.get(kind="runtime", attributes__unit="odoo-stg.service")
    Resource.objects.filter(pk=runtime.pk).update(status=runtime.status | {"mixed": True})
    url = f"/api/v1/models/discovery.resource/{runtime.pk}"
    found = buttons(make_admin(), url)
    assert found and set(found.values()) == {""}, found
    developer = team.person("dev", "developer", restart="all")
    grey = buttons(developer, env_url(team.envs["stg"]))
    assert grey and all("cannot tell for certain" in why for why in grey.values()), grey


def test_who_may_only_ask_by_now_gets_no_further_step(team):
    developer = team.person("dev", "developer")
    response = team.ask(developer)
    assert outcome(developer, response) == RUNS
    operation = Operation.objects.get(pk=response.json()["id"])
    assert activities.begin_execution(str(operation.pk), 0, 1) == ""
    step = activities.run_action(str(operation.pk))  # one step comes on its own
    assert step
    PersonCapability.objects.create(user=developer, capability="restart_service", level="request")
    nothing_starts(operation, step)


def test_an_approval_given_on_staging_does_not_count_for_production(team):
    operation = team.request(team.person("fc", "consultant"))
    assert team.approve(team.person("dev", "developer"), operation).status_code == 200
    approval = operation.approvals.get()
    Environment.objects.filter(pk=team.envs["stg"].pk).update(kind="production")
    assert approvals.approval_is_valid(approval) is False
    assert activities.begin_execution(str(operation.pk), approval.pk, 1) != ""
    assert state(operation) != S.RUNNING


def test_an_approver_without_the_right_to_approve_production_reads_the_plan(team):
    operation = team.request(team.person("fc", "consultant"))
    developer = team.person("dev", "developer")
    assert page(developer, operation)["plan_rows"]
    assert team.approve(developer, operation).status_code == 200
    services.transition(operation, S.WAITING_FOR_APPROVAL)
    services.transition(operation, S.QUEUED)
    assert page(developer, operation)["needs_code"] is True


def test_the_stops_are_read_once_in_a_pass(world, monkeypatch):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.samples(1, 1, BAD)
    calls: list[int] = []
    read = planned_stops.planned_stops

    def counted(environments, now):
        calls.append(1)
        return read(environments, now)

    monkeypatch.setattr("monitoring.readings.planned_stops", counted)
    evaluate_at(2)
    assert calls == [1]


def test_a_failed_operation_alarms_also_while_stopped_on_purpose(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.did("restart", 1, end=S.FAILED)
    # it never ran, so the stop on purpose still counts
    Operation.objects.filter(state=S.FAILED).update(updated_at=minute(1), started_at=None)
    odoo.samples(1, 3, BAD)
    assert odoo.alarms() == []
    assert incidents("operation_failed", environment=odoo.env).exists()


def test_the_database_size_alarms_also_while_stopped_on_purpose(world):
    odoo = Odoo(world)
    Setting.objects.filter(key="monitoring.database_size_limit_mb").update(value="1")
    values.forget()
    odoo.did("stop", 0)
    put_platform(0, 5_000_000)
    for i in range(1, 4):
        odoo.samples(i, i, BAD)
    assert odoo.alarms() == []
    assert incidents("database_size_high").exists()


@pytest.mark.parametrize("status, alarms", [(200, ["endpoint_failing"]), (503, [])])
def test_a_probe_without_a_process_state_is_seen_running_by_its_answer(world, status, alarms):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.samples(1, 3, {"http_status": status})  # started on the server by hand, or not
    odoo.samples(4, 7, {"http_status": 503})
    assert odoo.alarms() == alarms


def test_a_reason_that_cannot_be_stored_is_refused():
    for text in ("a\x00b", "\ud800"):
        with pytest.raises(ValidationError):
            services._extras("core.service.restart", text, None)
