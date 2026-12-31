"""A server's agent only gets steps of the operation's plan: the database decides what a step is,
not whoever asks for its task."""

import uuid
from typing import Any

import pytest
from cryptography.fernet import Fernet
from django.utils import timezone

from backup.models import BackupCopy
from backup.tests.backup_helpers import begin, odoo, take
from backup.tests.test_destination_test import Server, ask, destination
from backup.tests.test_send import backed_up, ready
from base.accounts import action_reasons as reasons
from base.audit.models import AuditEvent
from base.backup_storage import keys
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from deploy.models import Deployment
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.agents.operation_recovery import retry_operation
from fleet.operations import approvals, leases, services
from fleet.operations.actions import ACTIONS, agent_step
from fleet.operations.models import Operation, PlanRevision, ResourceLease
from fleet.tests.agents_helpers import make_agent
from fleet.tests.u6b1_retry_helpers import agent_operation
from server_config import services as server_config
from source.models import Commit, Repository
from tests import test_server_setup as server_setup
from tests.deploy_check_helpers import World
from workflows import activities, discovery_activities
from workflows.tests.service_control_helpers import host, make_runtime, verb_op
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State
KEYS = ("step_id", "task_type", "args", "resource", "host_id")
# these do their work in the worker and hand no step to an agent
WITHOUT_STEPS = {"noop.echo", "source.repository.verify", "source.repository.fetch"}
SERVER_SETUP = {"core.setup.look", "core.setup.apply"}  # they need a world of their own


def boss() -> Any:
    return make_admin(f"admin-{uuid.uuid4().hex[:8]}")


def marker() -> tuple[Operation, dict[str, Any]]:
    """A running operation with one step, and that step as the workflow gets it."""
    agent, _ = make_agent()
    operation = agent_operation(boss(), agent.host)
    step = activities.run_action(str(operation.pk))
    assert step is not None
    return Operation.objects.get(pk=operation.pk), step


def scan() -> tuple[Operation, list[dict[str, Any]]]:
    agent, _ = make_agent()
    operation, _ = services.create_operation(
        boss(), action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": agent.host_id}], idempotency_key="scan",
    )  # fmt: skip
    services.transition(operation, S.RUNNING)
    found = discovery_activities.begin_scan(str(operation.pk))
    return Operation.objects.get(pk=operation.pk), found


def changed(step: dict[str, Any], what: str) -> dict[str, Any]:
    other = {
        "task_type": "core.service.stop",
        "args": {"name": "/etc/secret-path"},
        "resource": "host:999999",
        "host_id": make_agent()[0].host_id,
        "step_id": "step-9",
    }
    return {**step, what: other[what]}


@pytest.mark.parametrize("what", ["task_type", "args", "resource", "host_id", "step_id"])
def test_a_step_that_is_not_in_the_plan_gets_no_task_and_no_lease(what):
    operation, step = marker()
    with pytest.raises(steps.StepRefused) as refused:
        steps.ensure_task(operation, **changed(step, what))
    assert refused.value.differs == ["step" if what == "step_id" else what]
    assert not AgentTask.objects.exists()
    assert not ResourceLease.objects.exists()


@pytest.mark.parametrize("what", ["task_type", "args", "resource", "host_id"])
def test_a_task_that_is_there_is_not_handed_to_a_call_that_differs(what):
    operation, step = marker()
    steps.ensure_task(operation, **step)
    with pytest.raises(steps.StepRefused):
        steps.ensure_task(operation, **changed(step, what))
    assert AgentTask.objects.count() == 1


def test_a_task_beside_the_plan_is_not_a_step():
    operation, step = marker()
    task = steps.ensure_task(operation, **step)
    AgentTask.objects.filter(pk=task.pk).update(step_id="step-1.ask-1")
    with pytest.raises(steps.StepRefused):
        steps.ensure_task(operation, **{**step, "step_id": "step-1.ask-1"})


def test_a_scan_step_is_checked_against_the_scan():
    operation, found = scan()
    with pytest.raises(steps.StepRefused):
        steps.ensure_task(operation, **{**found[0], "task_type": "noop.marker"})
    assert not AgentTask.objects.exists()


@pytest.mark.parametrize("what", ["task_type", "args", "resource", "host_id", "step_id"])
def test_the_refusal_ends_as_needs_attention_and_is_audited_without_values(what):
    operation, step = marker()
    verdict = activities.run_agent_task(str(operation.pk), **changed(step, what))
    assert verdict["outcome"] == "needs_attention"
    operation.refresh_from_db()
    assert operation.state == S.NEEDS_ATTENTION
    row = AuditEvent.objects.get(action="operation.needs_attention")
    assert row.detail["differs"] == ("step" if what == "step_id" else what)
    assert row.detail["reason"] == verdict["reason"] == steps.NOT_THE_PLANNED_STEP
    assert "secret-path" not in str(row.detail) and "999999" not in str(row.detail)
    assert not AgentTask.objects.exists()
    assert not ResourceLease.objects.filter(released_at=None).exists()


def test_a_retry_gets_the_same_task_also_when_the_plan_has_a_newer_revision():
    operation, step = marker()
    task = steps.ensure_task(operation, **step)
    content = services.latest_revision(operation).content
    newer = {**content, "effects": [{"effect": "agent_task", **step, "args": {"name": "m2"}}]}
    PlanRevision.objects.create(
        operation=operation, number=2, content=newer, digest=services.sha256_hex(newer)
    )
    assert steps.ensure_task(operation, **step).pk == task.pk
    # the newer one was never approved: its values do not count for the task that is there
    with pytest.raises(steps.StepRefused):
        steps.ensure_task(operation, **{**step, "args": {"name": "m2"}})


def test_a_retried_operation_with_a_newer_approved_plan_gets_the_same_task():
    agent, _ = make_agent()
    admin = boss()
    operation = agent_operation(admin, agent.host)
    task = steps.ensure_task(operation, **agent_step(operation.targets, {"name": "m1"}))
    services.transition(operation, S.NEEDS_ATTENTION)
    retry_operation(admin, operation)
    approvals.revise_plan(admin, operation, {"name": "m2"})
    approvals.approve_operation(admin, operation, 2)
    newer = agent_step(operation.targets, {"name": "m2"})
    assert steps.ensure_task(Operation.objects.get(pk=operation.pk), **newer).pk == task.pk


def accept(operation: Operation, found: list[dict[str, Any]]) -> None:
    """Each step gets its task; then what it held is given back, for the next action."""
    for one in found:
        steps.ensure_task(Operation.objects.get(pk=operation.pk), **{k: one[k] for k in KEYS})
        assert AgentTask.objects.filter(operation=operation, step_id=one["step_id"]).exists()
    held = ResourceLease.objects.filter(operation=operation, released_at=None)
    if names := list(held.values_list("resource", flat=True)):  # a scan only reads: it holds none
        leases.release(operation, names)


def deploy_check(user: Any, environment: Any) -> Operation:
    repository = Repository.objects.create(
        project=environment.project, use="main", address="git@git.example.com:acme/odoo.git",
        host="git.example.com", path="acme/odoo",
    )  # fmt: skip
    commit = Commit.objects.create(
        repository=repository, number="a" * 40, title="Fix VAT rounding",
        committed_at=timezone.now(), state="ready",
    )  # fmt: skip
    body = {"environment": environment.pk, "commit": commit.pk}
    response = api_as(user).post("/api/v1/models/deploy.deployment/", body, format="json")
    assert response.status_code == 201, response.content
    operation = Deployment.objects.get(pk=response.json()["id"]).operation
    assert operation
    return services.transition(operation, S.RUNNING)


def backup_transfers(world: Any, settings: Any) -> list[Operation]:
    """A destination test, and the send of a finished backup as the schedule starts it."""
    settings.SHISO_RECOVERY_KEYS = [Fernet.generate_key().decode()]
    keys.write_fingerprints()
    server, sender = Server(world.envs["A1-prod"]), boss()
    where = destination(server.env.client)
    tested = ask(sender, server.env, where.pk)
    accept(tested, begin(tested))
    backed_up(sender, server)
    ready()
    sent = BackupCopy.objects.get().operation
    assert sent is not None
    accept(sent, begin(sent))
    return [tested, sent]


def test_every_action_with_steps_has_them_accepted(world, settings, monkeypatch):
    monkeypatch.setattr("workflows.activities.ANSWER_SECONDS", 0)
    admin = boss()
    accepted: set[str] = set()

    operation, step = marker()
    accept(operation, [step])
    accepted.add(operation.action_type)

    operation, found = scan()
    accept(operation, found)
    accepted.add(operation.action_type)

    machine = host()
    make_agent(host=machine)
    make_runtime(machine, "a.service", [world.envs["A1-stg"]])
    make_runtime(machine, "b.service", [world.envs["A1-stg"]])
    for verb in ("restart", "start", "stop"):
        operation = verb_op(admin, verb, [env_target(world.envs["A1-stg"])], key=verb)
        services.transition(operation, S.RUNNING)
        given = activities.run_action(str(operation.pk))
        assert given is not None
        accept(operation, given.get("steps", [given]))
        accepted.add(operation.action_type)

    odoo([world.envs["B1-prod"]], "odoo.service")
    operation = take(admin, world.envs["B1-prod"])
    accept(operation, begin(operation))
    accepted.add(operation.action_type)

    accepted |= {operation.action_type for operation in backup_transfers(world, settings)}

    operation = deploy_check(admin, world.envs["B1-prod"])
    accept(operation, steps.planned(operation))  # its later questions: test_deploy_check_run.py
    accepted.add(operation.action_type)

    # a new action is proved here too
    assert accepted == set(ACTIONS) - WITHOUT_STEPS - SERVER_SETUP


def test_a_look_at_a_server_and_its_order_have_their_step_accepted(monkeypatch):
    server_config.replace_key()
    made = World(monkeypatch)
    type(made.c.host).objects.filter(pk=made.c.host.pk).update(machine_id="a" * 32)
    seen = server_setup.looked(made)
    order = server_setup.applied(made, {"result": "done", "text": []})
    assert {seen.action_type, order.action_type} == SERVER_SETUP
    for operation in (seen, order):  # a refused step leaves no task
        assert AgentTask.objects.filter(operation=operation).exists()


def test_a_kind_that_shiso_no_longer_knows_is_refused_not_a_crash():
    """The module of the operation was removed: its plan cannot be made anew."""
    operation, _ = marker()
    Operation.objects.filter(pk=operation.pk).update(
        action_type="gone.module.action", state=S.WAITING_FOR_APPROVAL
    )
    operation.refresh_from_db()
    with pytest.raises(approvals.OperationConflict, match=reasons.REVISE_STATE):
        approvals.revise_plan(operation.principal, operation, {})
