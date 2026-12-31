"""What a workflow says about a step or the end of an operation is not believed where the database
knows better."""

from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import services
from fleet.operations.models import Operation, ResourceLease
from source import jobs as source_jobs
from tests.test_plan_steps import changed, marker
from workflows import activities
from workflows.tests.long_job_helpers import answer
from workflows.tests.service_control_helpers import one_connection as one_connection
from workflows.tests.test_long_job import begin
from workflows.tests.test_long_job import server as server

pytestmark = pytest.mark.django_db


def test_the_word_of_a_fetch_is_not_written_on_another_operation(world):
    operation, _ = marker()
    fetched = getattr(source_jobs.fetched, "__wrapped__", source_jobs.fetched)
    with pytest.raises(ApplicationError):
        fetched(str(operation.pk), "works")
    assert Operation.objects.get(pk=operation.pk).result is None


def test_no_new_step_after_an_operation_needs_attention(world):
    operation, step = marker()
    services.transition(operation, Operation.State.NEEDS_ATTENTION)
    with pytest.raises(ValidationError):
        steps.ensure_task(operation, **step)
    assert not AgentTask.objects.exists()


def test_a_refusal_on_an_operation_that_needs_attention_is_written_once(world):
    operation, step = marker()
    services.transition(operation, Operation.State.NEEDS_ATTENTION)
    for _ in range(2):
        activities.run_agent_task(str(operation.pk), **changed(step, "task_type"))
    row = AuditEvent.objects.get(action="operation.step_refused")
    assert row.detail == {"differs": "task_type"}


def offered(operation: Operation, step: dict[str, Any]) -> None:
    steps.ensure_task(operation, **step)
    AgentTask.objects.update(last_offered_at=timezone.now())


def state(operation: Operation) -> str:
    return str(Operation.objects.get(pk=operation.pk).state)


@pytest.mark.parametrize("outcome", ["failed", "canceled"])
def test_an_end_is_not_believed_while_a_step_has_no_last_word(world, outcome):
    operation, step = marker()
    offered(operation, step)
    assert activities.finish(str(operation.pk), outcome, "x") == "needs_attention"
    assert state(operation) == Operation.State.NEEDS_ATTENTION
    assert ResourceLease.objects.filter(operation=operation, released_at=None).exists()


@pytest.mark.parametrize("outcome", ["failed", "canceled", "unsure"])
def test_an_operation_that_needs_attention_is_left_to_a_person(world, outcome):
    operation, step = marker()
    offered(operation, step)
    services.transition(operation, Operation.State.NEEDS_ATTENTION)
    assert activities.finish(str(operation.pk), outcome, "x") == "needs_attention"
    assert state(operation) == Operation.State.NEEDS_ATTENTION
    assert ResourceLease.objects.filter(operation=operation, released_at=None).exists()


def test_a_step_that_did_not_succeed_is_no_success_though_something_is_stored(world):
    operation, step = marker()
    offered(operation, step)
    Operation.objects.filter(pk=operation.pk).update(result={"output": {}})
    with pytest.raises(ApplicationError):
        activities.finish(str(operation.pk), "succeeded", "")
    assert state(operation) == Operation.State.RUNNING


def test_an_answer_that_is_not_judged_yet_frees_nothing(world, server):
    operation, planned = begin(make_admin(), world.envs["A1-stg"])
    task = steps.ensure_task(operation, **{k: v for k, v in planned[0].items() if k != "watch"})
    AgentTask.objects.update(last_offered_at=timezone.now())
    answer(task, {"message": "x", "may_run": True}, "execution_error")
    assert activities.finish(str(operation.pk), "failed", "x") == "needs_attention"
    assert ResourceLease.objects.filter(operation=operation, released_at=None).exists()


def test_success_of_an_operation_that_needs_attention_is_an_error(world):
    operation, _ = marker()
    services.transition(operation, Operation.State.NEEDS_ATTENTION)
    with pytest.raises(ApplicationError):
        activities.finish(str(operation.pk), "succeeded", "")
    assert state(operation) == Operation.State.NEEDS_ATTENTION
