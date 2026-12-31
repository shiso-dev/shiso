"""A check of a deploy that ends badly gives its place back, and none runs for ever."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from deploy import checking
from fleet.agents import steps
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.operations.models import Operation
from workflows import activities

from .deploy_check_helpers import STEP_KEYS, report
from .test_deploy_check_run import Deploys, world

__all__ = ["world"]
pytestmark = pytest.mark.django_db


def test_a_replaced_check_whose_server_did_not_answer_ends_and_frees_its_place(
    world: Deploys,
) -> None:
    deployment = world.ask(world.admin).json()["id"]
    first = world.operation(deployment)
    assert world.act(deployment, "check").status_code == 200
    world.run(first, [], check={"message": "no answer"}, check_state="failed")
    assert first.state == Operation.State.FAILED
    # only the second check still holds one of the environment's three places
    assert [world.ask(world.admin).status_code for _ in range(3)] == [201, 201, 409]


@pytest.mark.parametrize("minutes,state", [(59, "ready"), (61, "failed")])
def test_a_check_older_than_an_hour_is_ended(
    world: Deploys, monkeypatch: Any, minutes: int, state: str
) -> None:
    now = timezone.now
    later = SimpleNamespace(now=lambda: now() + timedelta(minutes=minutes))
    monkeypatch.setattr("deploy.checking.timezone", later)
    deployment = world.ask(world.admin).json()["id"]
    asked = world.run(world.operation(deployment))
    found = world.read(deployment)
    assert found["state"] == state
    if state == "failed":
        assert len(asked) == 1 and "one hour" in found["failure"]
        assert world.operation(deployment).state == Operation.State.FAILED


def test_the_free_disk_is_in_the_plan_and_not_in_what_the_operation_keeps(world: Deploys) -> None:
    found = world.checked(check=world.answer(free_mb="1200"))
    assert any("1,200 MB" in remark for remark in found["plan"]["remarks"])
    assert "free_mb" not in str(world.operation(found["id"]).result)


ONE = ["acme_prod/base,installed,18.0.1.3,0"]


def test_the_whole_page_counts_against_the_limit(world: Deploys, monkeypatch: Any) -> None:
    monkeypatch.setattr(checking, "MOST_READ", 2000)
    found = world.checked(answers=[world.facts(ONE, filler=[{"a": "x" * 3000}]), world.own()])
    assert found["state"] == "failed" and found["failure"] == checking.TOO_LONG


def test_the_answered_pages_are_read_once_for_each_question(
    world: Deploys, monkeypatch: Any
) -> None:
    real, read = checking.read, []

    def counted(tasks: list[AgentTask], environment_id: int) -> Any:
        read.append(len(tasks))
        return real(tasks, environment_id)

    monkeypatch.setattr(checking, "read", counted)
    pages = [world.facts(next="acme_prod/base"), world.facts([]), world.own()]
    deployment = world.ask(world.admin).json()["id"]
    asked = world.run(world.operation(deployment), pages)
    assert world.read(deployment)["state"] == "ready"
    assert len(read) <= len(asked) + 1  # and once more for the plan


def server_answered(world: Deploys) -> tuple[Operation, dict[str, Any], AgentTask]:
    """A check whose first step the server has answered; SHISO has not read it yet."""
    operation = world.operation(world.ask(world.admin).json()["id"])
    step = world.jobs.begin_check(str(operation.pk))
    given = {key: step[key] for key in STEP_KEYS}
    task = steps.ensure_task(operation, **given)
    report(task, "succeeded", world.answer(), None)
    return operation, given, task


def test_an_answer_that_came_too_late_ends_the_check_in_words(world: Deploys) -> None:
    operation, _, _ = server_answered(world)
    assert world.jobs.next_step(str(operation.pk)) == {"failed": checking.DID_NOT_END}


def test_the_plan_has_the_time_at_which_the_server_answered(
    world: Deploys, monkeypatch: Any
) -> None:
    def days_later() -> None:
        later = SimpleNamespace(now=lambda: timezone.now() + timedelta(days=2))
        monkeypatch.setattr(checking, "timezone", later)

    deployment = world.ask(world.admin).json()["id"]
    operation = world.operation(deployment)
    world.run(operation, between=days_later)
    answered = AgentTaskResult.objects.get(
        task__operation=operation, task__step_id="step-1", state="succeeded"
    ).received_at
    assert world.read(deployment)["checked_at"] == answered.isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("question", ["not asked", "open", "failed"])
def test_a_check_has_not_succeeded_before_its_plan_is_stored(world: Deploys, question: str) -> None:
    operation, given, _ = server_answered(world)
    activities.run_agent_task(str(operation.pk), **given)
    if question != "not asked":
        step = world.jobs.next_step(str(operation.pk))["step"]
        task = steps.ensure_task(operation, **{key: step[key] for key in STEP_KEYS})
        if question == "failed":
            report(task, "failed", {"message": "no"}, "execution_error")
    with pytest.raises(ApplicationError, match="not reporting success"):
        activities.finish(str(operation.pk), "succeeded", "")
