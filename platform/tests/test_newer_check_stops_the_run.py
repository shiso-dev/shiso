"""An action plans from what SHISO has stored. When that says something else by the time of the run,
nothing runs, also with a valid approval of the earlier version."""

import pytest
from django.core.exceptions import ValidationError
from temporalio.exceptions import ApplicationError

from fleet.agents.models import AgentTask
from fleet.operations import approvals
from fleet.operations.models import ResourceLease
from fleet.tests.agents_helpers import make_host
from workflows import activities

from .shared_plan_helpers import Shared, change, step

pytestmark = pytest.mark.django_db
CHANGED = "The server changed since the plan. Check again."
HOST = 0  # the fixture's


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action(runs_plan=True)
    global HOST
    HOST = make_host("debian").pk
    world.box = [step(HOST)]
    return world


def running(world: Shared):
    operation = world.create(world.prod)
    assert world.approve(world.boss, operation).status_code == 200
    approval = operation.approvals.get()
    assert activities.begin_execution(str(operation.pk), approval.pk, 1) == ""
    return operation


@pytest.mark.parametrize("newer", ["another_result", "refused"])
def test_a_run_is_refused_before_its_first_step(world, newer):
    operation = running(world)
    world.box = (
        [step(HOST, name="second")]
        if newer == "another_result"
        else [ValidationError("The server refused.")]
    )
    with pytest.raises(ApplicationError) as refused:
        activities.run_action(str(operation.pk))
    assert refused.value.message == CHANGED
    assert refused.value.non_retryable
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()


def test_also_an_action_that_hands_out_no_steps_itself_is_refused(world):
    world.action(runs_plan=False)  # it reads the check: its effects say whom the change reaches
    world.box = [change(world.prod, world.other)]
    operation = running(world)
    world.box = [change(world.prod, world.other, after="20261225-1")]
    with pytest.raises(ApplicationError) as refused:
        activities.run_action(str(operation.pk))
    assert refused.value.message == CHANGED
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()


def test_a_run_with_the_same_result_gets_its_step(world):
    operation = running(world)
    given = activities.run_action(str(operation.pk))
    assert given is not None and given["args"] == {"name": "first"}


def test_check_again_makes_a_new_version_only_for_another_result(world):
    operation = world.create(world.prod)
    assert world.approve(world.boss, operation).status_code == 200
    assert approvals.revise_plan(world.boss, operation, {}).number == 1
    assert approvals.approval_is_valid(operation.approvals.get())
    world.box = [step(HOST, name="second")]
    assert approvals.revise_plan(world.boss, operation, {}).number == 2
    assert approvals.approval_is_valid(operation.approvals.get()) is False
