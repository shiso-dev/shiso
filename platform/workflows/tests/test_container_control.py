"""A Compose service is controlled through the name its one container has now (DECISIONS 23
and 24). A service that cannot be told apart, or has several containers, is refused at the plan."""

import copy
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from temporalio.exceptions import ApplicationError

from base.tests.authority_helpers import world as world
from base.tests.discovery_ingest_helpers import outputs
from base.tests.invitations_grants_helpers import make_admin
from base.tests.operations_helpers import env_target
from discovery.ingest import ingest
from discovery.models import Resource, Scan
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import services
from fleet.operations.models import Operation, PlanRevision
from fleet.tests.agents_helpers import make_agent, make_host, make_operation
from workflows import activities

from .service_control_helpers import host, make_runtime, report, verb_op
from .service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State


def compose(world: Any, env: str = "A1-stg", **status: Any) -> Resource:
    runtime = make_runtime(host(), "acme/odoo", [world.envs[env]], flavor="compose")
    runtime.attributes = {"project": "acme", "service": "odoo"}
    runtime.status = {"state": "running", "container": "acme-odoo-1", "containers": 1, **status}
    runtime.save()
    return runtime


def effect(op: Operation) -> dict[str, Any]:
    found: dict[str, Any] = PlanRevision.objects.get(operation=op).content["effects"][0]
    return found


def test_a_compose_service_is_controlled_by_the_name_of_its_container(world):
    env = world.envs["A1-stg"]
    runtime = compose(world)
    op = verb_op(make_admin(), "restart", [env_target(env)])
    assert op.state == S.QUEUED  # staging and `own`: the same rule as a systemd service
    assert effect(op) == {
        "effect": "agent_task", "step_id": "step-1", "task_type": "core.service.restart",
        "args": {"container": "acme-odoo-1", "probe": f"e{env.pk}", "wait_seconds": 120},
        "resource": f"service:{runtime.host_id}.acme-odoo-1", "host_id": runtime.host_id,
    }  # fmt: skip


def test_a_server_target_takes_exactly_one_of_unit_and_container(world):
    runtime = compose(world)
    server = [{"type": "host", "id": runtime.host_id}]
    admin = make_admin()
    op = verb_op(admin, "stop", server, {"container": "acme-odoo-1"})
    assert op.state == S.WAITING_FOR_APPROVAL  # a server target always waits
    assert effect(op)["args"] == {"container": "acme-odoo-1"}
    for arguments in (
        {"container": "acme-odoo-1", "unit": "odoo.service"}, {"container": "acme-odoo"},
        {"container": "/acme-odoo-1"}, {"container": "acme-odoo-1\n"}, {"container": ".."},
        {"container": ""}, {"container": 1}, {"container": "a%2fb"}, {"container": "a" * 300},
        {"container": "other-db-1"},
    ):  # fmt: skip
        with pytest.raises(ValidationError):
            verb_op(admin, "stop", server, arguments, key="bad")
    with pytest.raises(ValidationError):
        verb_op(
            admin,
            "stop",
            [env_target(world.envs["A1-stg"])],
            {"container": "acme-odoo-1"},
            key="env",
        )


def test_a_service_with_several_containers_is_refused_with_the_count(world):
    compose(world, containers=2)
    with pytest.raises(ValidationError) as refused:
        verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    assert "This service has 2 containers; SHISO can control a service with one." in str(
        refused.value
    )


@pytest.mark.parametrize("name", ["x" * 128, "x" * 120, "", None, "a b", "-x1"])
def test_a_container_name_that_does_not_fit_is_refused_not_shortened(world, name):
    compose(world, container=name)
    with pytest.raises(ValidationError) as refused:
        verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    assert "name" in str(refused.value)
    assert not Operation.objects.filter(action_type__startswith="core.").exists()


@pytest.mark.parametrize("attributes", [{"project": "", "service": ""}, {}])
def test_a_container_outside_compose_is_refused(world, attributes):
    runtime = compose(world)
    runtime.attributes = attributes
    runtime.save()
    with pytest.raises(ValidationError) as refused:
        verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    assert "Compose" in str(refused.value)


def test_units_and_containers_of_one_environment_are_steps_of_one_operation(world):
    env = world.envs["A1-stg"]
    compose(world)
    make_runtime(host(), "zeta.service", [env])
    op = verb_op(make_admin(), "stop", [env_target(env)])
    plan = PlanRevision.objects.get(operation=op).content["effects"]
    assert [e["args"] for e in plan] == [{"unit": "zeta.service"}, {"container": "acme-odoo-1"}]


def test_a_renamed_container_after_the_plan_is_not_touched_and_a_recreated_one_is(world):
    runtime = compose(world)
    make_agent(host=runtime.host)
    op = verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    services.transition(op, S.RUNNING)
    runtime.status = {**runtime.status, "container": "acme-odoo-2"}
    runtime.save()
    with pytest.raises(ApplicationError):
        activities.run_action(str(op.pk))
    assert not AgentTask.objects.exists()
    runtime.status = {**runtime.status, "container": "acme-odoo-1"}  # recreated: the same name
    runtime.save()
    assert activities.run_action(str(op.pk))


def test_the_state_the_agent_read_last_is_the_containers_status(world):
    runtime = compose(world)
    make_agent(host=runtime.host)
    op = verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    services.transition(op, S.RUNNING)
    step = activities.run_action(str(op.pk))
    assert step is not None
    report(steps.ensure_task(op, **step))
    assert activities.run_agent_task(str(op.pk), **step)["outcome"] == "succeeded"
    runtime.refresh_from_db()
    assert runtime.status == {"state": "exited", "container": "acme-odoo-1", "containers": 1}


def test_a_scan_counts_the_containers_of_a_service():
    server = make_host("debian")
    data = copy.deepcopy(outputs("debian", "odoo_files-mirrored"))
    containers = data["discover.compose"]["containers"]["items"]
    odoo = next(c for c in containers if (c["project"], c["service"]) == ("shop", "odoo"))
    containers.append({**odoo, "name": "shop-odoo-2"})
    ingest(Scan.objects.create(operation=make_operation(), host=server), data)
    status = Resource.objects.get(kind="runtime", name="shop/odoo").status
    assert (status["container"], status["containers"]) == ("shop-odoo-1", 2)
    assert Resource.objects.get(kind="runtime", name="erp18/odoo").status["containers"] == 1
