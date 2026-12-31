"""A check of a deploy that ends badly gives its place back, and none runs for ever."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from deploy.actions import ACTION
from fleet.agents import steps
from fleet.operations.models import Operation

from .deploy_check_helpers import STEP_KEYS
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


def test_each_step_asked_for_is_one_the_action_names(world: Deploys, monkeypatch: Any) -> None:
    real = steps.ensure_task
    seen = []

    def named(operation: Operation, **given: Any) -> Any:
        assert ACTION.steps
        step = next(s for s in ACTION.steps(operation) if s["step_id"] == given["step_id"])
        assert {key: step[key] for key in STEP_KEYS} == given
        seen.append(step["step_id"])
        return real(operation, **given)

    monkeypatch.setattr(steps, "ensure_task", named)
    pages = [world.facts(next="acme_prod/base"), world.facts([]), world.own()]
    found = world.checked(answers=pages)
    assert found["state"] == "ready"
    assert set(seen) == {"step-1", "facts-1", "facts-2", "facts-3"}


def test_the_free_disk_is_in_the_plan_and_not_in_what_the_operation_keeps(world: Deploys) -> None:
    found = world.checked(check=world.answer(free_mb="1200"))
    assert any("1,200 MB" in remark for remark in found["plan"]["remarks"])
    assert "free_mb" not in str(world.operation(found["id"]).result)
