"""A change that reaches another environment, or something that nobody can place, needs an approval
and the two-step code in every kind of environment, whoever in SHISO asks."""

from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from base.accounts import permission_keys
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import actions, services
from fleet.operations.actions import Action
from fleet.operations.models import Operation
from fleet.service_control import planning
from fleet.tests.agents_helpers import make_agent, make_host
from fleet.tests.operations_helpers import set_state
from server_config import services as server_config
from workflows import activities

from .deploy_check_helpers import OTHER_SERVICE, World
from .shared_plan_helpers import Shared, change, read, restate, step

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    return Shared(monkeypatch)


def reach(world: Shared, env, how: str) -> list[dict[str, Any]]:
    if how == "shared":
        return [change(env, world.other)]
    return [change(env, unassigned=True)]


def refused_for_the_code(response) -> None:
    assert response.status_code == 400, response.content
    assert "code" in response.json()


@pytest.mark.parametrize("how", ["shared", "unassigned"])
@pytest.mark.parametrize("kind", ["dev", "stg"])
def test_a_shared_change_waits_for_approval_and_the_code_outside_production(world, kind, how):
    env = getattr(world, kind)
    world.action()
    world.box = reach(world, env, how)
    operation = world.create(env)
    assert operation.state == "waiting_for_approval"
    refused_for_the_code(world.approve(world.boss, operation, code=False))
    assert world.approve(world.boss, operation).status_code == 200


def test_a_change_that_reaches_nobody_else_waits_for_nothing(world):
    world.action()
    world.box = [change(world.stg)]
    assert world.create(world.stg).state == "queued"


def test_a_second_approver_can_still_approve_a_shared_change_that_is_queued(world):
    world.action()
    world.box = [change(world.stg, world.other)]
    operation = world.create(world.stg)
    second = world.person("second", "operations", world.a, world.z)
    assert world.approve(world.boss, operation).status_code == 200
    assert world.approve(second, operation).status_code == 200


def test_the_code_is_asked_also_for_an_action_that_always_needs_approval(world):
    world.action(non_production_exempt=False)
    world.box = [change(world.stg, world.other)]
    operation = world.create(world.stg)
    refused_for_the_code(world.approve(world.boss, operation, code=False))


def test_only_an_administrator_approves_a_change_that_reaches_something_unassigned(world):
    world.action()
    world.box = [change(world.prod, unassigned=True)]
    operation = world.create(world.prod)
    ann = world.person("ann", "operations", world.a, world.z, world.y)
    assert read(ann, operation)["actions"]["approve"]["allowed"] is False
    assert world.approve(ann, operation).status_code == 403
    assert not operation.approvals.exists()
    assert world.approve(world.boss, operation).status_code == 200


def test_a_requester_without_the_production_level_cannot_ask_for_a_shared_change(world):
    world.action(capability=permission_keys.RESTART_SERVICE)
    dev = world.person("dora", "developer", world.a)  # restart: non-production only
    world.box = [change(world.stg, world.other)]
    with pytest.raises(PermissionDenied) as refused:
        world.create(world.stg, dev)
    assert str(refused.value) == "Your role does not allow this operation on these targets."
    assert not Operation.objects.exists()


def test_the_same_requester_asks_for_a_change_that_reaches_nobody_else(world):
    world.action(capability=permission_keys.RESTART_SERVICE)
    world.box = [change(world.stg)]
    assert world.create(world.stg, world.person("dora", "developer", world.a)).state == "queued"


@pytest.mark.parametrize("shared", [True, False])
def test_stopping_a_running_shared_job_asks_the_production_level(world, shared):
    world.action(
        capability=permission_keys.RESTART_SERVICE, cancel_task="noop.cancel", runs_plan=True
    )
    world.box = [change(world.stg, *([world.other] if shared else []))]
    operation = world.create(world.stg)
    set_state(Operation.objects.filter(pk=operation.pk), "running")
    dev = world.person("dora", "developer", world.a)
    assert read(dev, operation)["actions"]["cancel"]["allowed"] is (not shared)


def queued_then_shared(world: Shared, host_id: int = 0) -> Operation:
    """Created to run without approval; its latest plan reaches another environment."""
    world.action(runs_plan=True)
    world.box = [step(host_id)]
    operation = world.create(world.stg)
    assert operation.state == "queued"
    restate(operation, [step(host_id, world.other)])
    return operation


def test_the_worker_does_not_start_a_queued_operation_that_became_shared(world):
    operation = queued_then_shared(world)
    assert activities.begin_execution(str(operation.pk), 0, 0) != ""
    operation.refresh_from_db()
    assert operation.state != "running"


def test_no_task_is_issued_without_approval_for_a_change_that_became_shared(world):
    host = make_host("debian")
    make_agent(host=host)
    operation = queued_then_shared(world, host.pk)
    given = {k: v for k, v in step(host.pk).items() if k in ("step_id", "task_type", "args")}
    with pytest.raises(ValidationError, match="no live approval"):
        steps.ensure_task(operation, **given, resource=f"host:{host.pk}", host_id=host.pk)
    assert not AgentTask.objects.exists()


@pytest.mark.parametrize("entry", [f"service:{OTHER_SERVICE}", "unknown"])
def test_what_the_servers_check_found_makes_the_plan_need_approval(monkeypatch, entry):
    world = World(monkeypatch)
    answer = world.answer(shared=[entry], shared_text=["made up"])
    checked, _ = world.check(answer)
    assert checked.result is not None
    kept = checked.result["output"]
    targets = [{"type": "environment", "id": world.env.pk}]
    assert not planning.not_own(targets), "the live look alone would already ask"

    deploy = Action(
        title="Deploy test", version=1, validate=lambda a: a,
        plan=lambda *_: server_config.plan_effects(kept), requires_approval=True,
        non_production_exempt=True, target_types=frozenset({"environment"}),
    )  # fmt: skip
    monkeypatch.setitem(actions.ACTIONS, "test.deploy_like", deploy)
    operation, _ = services.create_operation(
        world.admin, action_type="test.deploy_like", action_version=1, arguments={},
        idempotency_key="deploy", targets=targets,
    )  # fmt: skip
    assert operation.state == "waiting_for_approval"
