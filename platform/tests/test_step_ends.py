"""What a workflow says about a step or the end of an operation is not believed where the database
knows better."""

import pytest
from django.core.exceptions import ValidationError
from temporalio.exceptions import ApplicationError

from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import services
from fleet.operations.models import Operation
from source import jobs as source_jobs
from tests.test_plan_steps import changed, marker
from workflows import activities
from workflows.tests.service_control_helpers import one_connection as one_connection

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
