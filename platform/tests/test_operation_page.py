"""The page of an operation: steps in words, approving never moves the progress back, and the
production sign at environments a change also reaches."""

import ast
import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.operations import actions
from fleet.operations.models import Approval, Operation
from fleet.tests.agents_helpers import make_agent, make_task

from .shared_plan_helpers import Shared, change, read, restate

pytestmark = pytest.mark.django_db
AGENT = Path(__file__).resolve().parents[2] / "agent"
TASK_TYPE = re.compile(r'"((?:core|discover|noop)(?:\.[a-z_]+){1,2}|host\.facts)"')


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    world.box = [change(world.stg)]
    return world


def test_every_task_type_of_the_agent_has_a_name():
    found = {
        match
        for path in AGENT.rglob("*.go")
        if not path.name.endswith("_test.go")
        for match in TASK_TYPE.findall(path.read_text(encoding="utf-8"))
    }
    assert {"core.service.restart", "discover.edge", "core.deploy.check"} <= found
    assert not {t for t in found if actions.step_title(t) == t}


def test_a_step_reads_in_words(world):
    operation = world.create(world.stg)
    step = {"step_id": "step-1", "task_type": "core.service.restart"}
    restate(operation, [{**step, "effect": "agent_task", "args": {"unit": "o.service"}}])
    Operation.objects.filter(pk=operation.pk).update(
        action_type="core.service.restart", state=Operation.State.FAILED
    )
    [shown] = read(world.boss, operation)["steps"]
    assert (shown["type"], shown["title"]) == ("core.service.restart", "Restart service")
    assert shown["status_look"]["label"] == "Not run"


def approved(world) -> tuple[Operation, Approval]:
    world.box = [change(world.prod)]
    operation = world.create(world.prod, world.person("rita", "developer", world.a))
    assert read(world.boss, operation)["passed_approval"] is False
    ann = world.person("ann", "operations", world.a)
    assert world.approve(ann, operation).status_code == 200
    return operation, operation.approvals.get()


@pytest.mark.parametrize("end", ["nothing", "expired", "invalidated", "right"])
def test_a_queued_operation_passed_approval_while_it_stands(world, end):
    operation, approval = approved(world)
    if end == "expired":
        Approval.objects.filter(pk=approval.pk).update(expires_at=timezone.now() - timedelta(1))
    if end == "invalidated":
        Approval.objects.filter(pk=approval.pk).update(invalidated_at=timezone.now())
    if end == "right":
        Grant.objects.filter(user=approval.approver).delete()
    data = read(world.boss, operation)
    assert data["state"] == "queued"
    assert data["passed_approval"] is (end == "nothing")


def test_what_needs_no_approval_has_passed_that_step(world):
    operation = world.create(world.stg)
    data = read(world.boss, operation)
    assert (data["state"], data["passed_approval"]) == ("queued", True)


def test_approve_is_hidden_while_a_valid_approval_stands(world):
    form = api_as(world.boss).get("/api/v1/views/operations.Operation").json()["form"]
    assert '["passed_approval", "=", true]' in json.dumps(form)


def test_production_among_the_others_has_its_sign(world):
    Environment.objects.filter(pk=world.other.pk).update(kind="production")
    world.box = [change(world.stg, world.other, world.third)]
    data = read(world.boss, world.create(world.stg))
    yankee, zulu = data["also_affects"]  # by number
    assert data["also_affects_production"] == [zulu]
    marked = [r["what"] for r in data["plan_rows"] if r.get("production")]
    assert marked == [f"Also affects {zulu}"] and yankee not in str(marked)


def test_a_count_does_not_say_whether_one_is_production(world):
    Environment.objects.filter(pk=world.other.pk).update(kind="production")
    world.box = [change(world.stg, world.other)]
    rita = world.person("rita", "developer", world.a)
    data = read(rita, world.create(world.stg, rita))
    assert data["also_affects_production"] == []
    assert not [r for r in data["plan_rows"] if "production" in r]


def test_who_does_not_read_the_plan_gets_no_production_sign(world):
    operation = world.create(world.stg)
    carl = world.person("carl", "functional_consultant", world.a)
    assert "also_affects_production" not in read(carl, operation)


@pytest.mark.parametrize("changed", [True, False])
def test_revise_plans_again_and_only_a_changed_plan_needs_approval_again(world, changed):
    operation, approval = approved(world)
    if changed:
        world.box = [change(world.prod, world.other)]
    url = f"/api/v1/models/operations.operation/{operation.pk}/actions/revise"
    answer = api_as(operation.principal).post(url, {}, format="json")
    assert answer.status_code == 200, answer.content
    approval.refresh_from_db()
    assert answer.json()["state"] == ("waiting_for_approval" if changed else "queued")
    assert (approval.invalidated_at is not None) is changed


def test_what_needs_no_approval_says_so(world):
    assert read(world.boss, world.create(world.stg))["approval_note"] == (
        "This operation needs no approval."
    )
    operation, _ = approved(world)
    assert read(world.boss, operation)["approval_note"] == ""


@pytest.mark.parametrize("state", ["failed", "rejected"])
def test_a_step_without_a_message_gives_the_servers_code_or_says_there_is_none(world, state):
    operation = a_step(world, state=state)
    assert read(world.boss, operation)["steps"][0]["note"] == "The server gave no reason."
    AgentTaskResult.objects.create(
        task=AgentTask.objects.get(operation=operation), state=state, error_code="lock_timeout",
        journal_seq=1, fence="not_applicable",
    )  # fmt: skip
    assert read(world.boss, operation)["steps"][0]["note"] == (
        "Reason given by the server: lock_timeout."
    )


def test_every_reason_a_step_needs_attention_has_a_sentence():
    found = set()
    for path in (Path(__file__).resolve().parents[1] / "fleet" / "agents").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and len(node.args) == 2:
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if name in ("flag", "_unsure") and isinstance(node.args[1], ast.Constant):
                    found.add(node.args[1].value)
            if isinstance(node, ast.FunctionDef) and node.name == "_attention_reason":
                for answer in ast.walk(node):
                    if isinstance(answer, ast.Return) and isinstance(answer.value, ast.Constant):
                        found.add(answer.value.value)
    found.discard("")
    assert {
        "stale_fence", "interrupted", "no_result", "still_stopping", "job_may_run",
        "start_not_readable", "agent_protocol_unsupported",
    } <= found  # fmt: skip
    assert not found - set(actions.ATTENTION_WORDS)


def a_step(world: Shared, **end: Any) -> Operation:
    operation = world.create(world.stg)
    task = make_task(make_agent()[0], operation=operation, type="noop.marker", generation=1)
    message = end.pop("message", "")
    AgentTask.objects.filter(pk=task.pk).update(**end)
    if message:
        AgentTaskResult.objects.create(
            task=task, state="failed", output={"message": message}, journal_seq=1,
            fence="not_applicable",
        )  # fmt: skip
    return operation


def test_a_step_that_needs_attention_says_so_in_words(world):
    operation = a_step(world, state="started", needs_attention=True, attention_reason="no_result")
    [step] = read(world.boss, operation)["steps"]
    assert step["status_look"]["label"] == "Needs attention"
    assert step["attention_reason"] == "no_result"
    assert step["note"] == actions.ATTENTION_WORDS["no_result"]
    # which step it is: for full readers only (0100)
    [step] = read(world.person("con", "functional_consultant", world.a), operation)["steps"]
    assert step["status_look"]["label"] == "Running"
    assert not {"note", "needs_attention", "attention_reason"} & set(step)


@pytest.mark.parametrize("role", ["administrator", "functional_consultant"])
def test_a_failed_step_says_why_or_that_the_reader_does_not_see_it(world, role):
    operation = a_step(world, state="failed", message="Job for o.service failed.")
    reader = world.boss if role == "administrator" else world.person("con", role, world.a)
    [step] = read(reader, operation)["steps"]
    if role == "administrator":
        assert (step["message"], step.get("note")) == ("Job for o.service failed.", None)
    else:
        assert "message" not in step
        assert step["note"] == "You do not see the reason: that needs full access to the logs."
