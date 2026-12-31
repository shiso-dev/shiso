"""A step that only reads changes nothing on a server, so one whose end nobody heard is "failed":
no person has to look. A step that changes something stays "needs attention"."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.runner import errors
from base.tests.outbox_helpers import admin_and_client
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.agents.tasks import OBSERVATION_TYPES
from fleet.operations.models import Operation
from fleet.tests.a5_steps_helpers import approved_step
from fleet.tests.agents_helpers import make_agent
from workflows import activities

pytestmark = pytest.mark.django_db
admin_and_client = admin_and_client  # the fixture, imported for pytest to find


@pytest.fixture(autouse=True)
def _keep_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """An activity closes stale connections around itself, which a test inside its transaction
    cannot do."""
    for module in (errors, activities):
        monkeypatch.setattr(module, "close_old_connections", lambda: None)


def unanswered(admin: Any, target: Any, task_type: str, args: dict[str, Any]) -> AgentTask:
    """The agent fetched the task and never said how it ended; its time is over."""
    agent, _ = make_agent()
    step: dict[str, Any] = {
        "step_id": "step-1",
        "host_id": agent.host_id,
        "task_type": task_type,
        "args": args,
        "resource": f"service:{agent.host_id}.odoo.service",
    }
    operation = approved_step(admin, target, **step)
    activities.begin_execution(str(operation.pk), operation.approvals.get().pk, 0)
    task = steps.ensure_task(operation, **step)
    then = timezone.now() - timedelta(hours=1)
    AgentTask.objects.filter(pk=task.pk).update(
        last_offered_at=then, issued_at=then - timedelta(hours=1), expires_at=then
    )
    return task


@pytest.mark.parametrize("task_type", sorted(OBSERVATION_TYPES))
def test_a_reading_step_without_an_answer_is_failed(admin_and_client: tuple[Any, Any], task_type):
    task = unanswered(*admin_and_client, task_type, {})
    verdict = steps.verdict(task)
    task.refresh_from_db()
    assert (verdict.outcome, task.needs_attention) == ("failed", False)
    assert verdict.reason


def test_a_service_action_without_an_answer_stays_needs_attention(
    admin_and_client: tuple[Any, Any],
):
    """Holds already."""
    task = unanswered(*admin_and_client, "core.service.restart", {"unit": "odoo.service"})
    verdict = steps.verdict(task)
    assert (verdict.outcome, verdict.reason) == ("needs_attention", "no_result")


@pytest.mark.parametrize(
    "task_type, args, state",
    [
        ("core.deploy.check", {"unit": "shiso-job-deploy-e1.service"}, Operation.State.FAILED),
        ("discover.systemd", {}, Operation.State.FAILED),
        # holds already:
        ("core.service.restart", {"unit": "odoo.service"}, Operation.State.NEEDS_ATTENTION),
    ],
)
def test_a_worker_that_breaks_after_the_task_was_fetched(
    admin_and_client: tuple[Any, Any], task_type, args, state
):
    task = unanswered(*admin_and_client, task_type, args)
    activities.finish(str(task.operation_id), "unsure", "the worker broke")
    assert Operation.objects.get(pk=task.operation_id).state == state
