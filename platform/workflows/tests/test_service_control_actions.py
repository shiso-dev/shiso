"""M06-7 platform side: who may control a service, when it waits for approval, what it refuses."""

from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from base.accounts.models import PersonCapability
from base.audit.models import AuditEvent
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import env_target
from fleet.agents import tasks
from fleet.operations import leases
from fleet.operations.actions import ACTIONS, needs_approval, production_class
from fleet.operations.models import Operation, OutboxEvent, PlanRevision
from fleet.tests.agents_helpers import make_operation

from .service_control_helpers import LEASE_TTL, host, make_runtime, verb_op

pytestmark = pytest.mark.django_db
S = Operation.State


def effect(op: Operation) -> dict[str, Any]:
    step: dict[str, Any] = PlanRevision.objects.get(operation=op).content["effects"][0]
    return step


def test_the_plan_is_one_core_task_bound_to_the_host_and_the_service(world):
    h = host()
    make_runtime(h, "odoo-a1.service", [world.envs["A1-stg"]])
    op = verb_op(make_admin(), "restart", [env_target(world.envs["A1-stg"])])
    assert effect(op) == {
        "effect": "agent_task", "step_id": "step-1", "task_type": "core.service.restart",
        "args": {"unit": "odoo-a1.service", "probe": f"e{world.envs['A1-stg'].pk}",
                 "wait_seconds": 120},
        "resource": f"service:{h.pk}.odoo-a1.service",
        "host_id": h.pk,
    }  # fmt: skip


def test_a_server_target_names_an_adopted_unit_and_nothing_else(world):
    h = host()
    make_runtime(h, "odoo-a1.service", [world.envs["A1-stg"]])
    admin = make_admin()
    op = verb_op(admin, "stop", [{"type": "host", "id": h.pk}], {"unit": "odoo-a1.service"})
    assert effect(op)["task_type"] == "core.service.stop"
    for arguments in (
        {},
        {"unit": "sshd.service"},
        {"unit": "odoo-*.service"},
        {"unit": "-x.service"},
        {"unit": "a@1.service"},
        {"unit": 1},
    ):
        with pytest.raises(ValidationError):
            verb_op(admin, "stop", [{"type": "host", "id": h.pk}], arguments, key="k2")
    with pytest.raises(ValidationError):  # an environment finds its own service
        verb_op(
            admin, "stop", [env_target(world.envs["A1-stg"])], {"unit": "odoo-a1.service"}, key="k3"
        )


def test_non_production_by_a_permitted_person_runs_without_approval(world):
    make_runtime(host(), "odoo-a1.service", [world.envs["A1-stg"]])
    dev = make_user("dev")
    grant(dev, "developer", environment=world.envs["A1-stg"])
    op = verb_op(dev, "restart", [env_target(world.envs["A1-stg"])])
    assert op.state == S.QUEUED
    created = AuditEvent.objects.get(action="operation.created", target_id=str(op.pk))
    assert created.detail["approval"] == "approval not required: non-production"
    assert not needs_approval(op.action_type, op.targets)
    go = OutboxEvent.objects.get(operation=op, kind="approval_signal")  # starts it without approval
    assert go.payload["approval_id"] == 0


def test_production_waits_for_approval_and_the_code(world):
    make_runtime(host(), "odoo-a1p.service", [world.envs["A1-prod"]])
    admin = make_admin()
    op = verb_op(admin, "restart", [env_target(world.envs["A1-prod"])])
    assert op.state == S.WAITING_FOR_APPROVAL
    assert not OutboxEvent.objects.filter(operation=op, kind="approval_signal").exists()
    assert (
        "approval"
        not in AuditEvent.objects.get(action="operation.created", target_id=str(op.pk)).detail
    )
    from base.tests.approvals_helpers import URL
    from base.tests.invitations_grants_helpers import api_as

    response = api_as(admin).post(
        f"{URL}{op.pk}/actions/approve", {"plan_revision": 1}, format="json"
    )
    assert response.status_code == 400 and "code" in response.json()  # decision 0147


def test_a_server_target_needs_the_production_code_too(world):
    h = host()
    make_runtime(h, "odoo-a1p.service", [world.envs["A1-prod"]])
    admin = make_admin()
    op = verb_op(admin, "restart", [{"type": "host", "id": h.pk}], {"unit": "odoo-a1p.service"})
    assert op.state == S.WAITING_FOR_APPROVAL
    from base.tests.approvals_helpers import URL
    from base.tests.invitations_grants_helpers import api_as

    body = {"plan_revision": 1}
    response = api_as(admin).post(f"{URL}{op.pk}/actions/approve", body, format="json")
    assert response.status_code == 400 and "code" in response.json()  # decision 0147


def test_a_person_without_the_permission_gets_403(world):
    make_runtime(host(), "odoo-a1.service", [world.envs["A1-stg"]])
    make_runtime(host(), "odoo-a1p.service", [world.envs["A1-prod"]])
    consultant, dev = make_user("fc"), make_user("dev")
    grant(consultant, "functional_consultant", client=world.a)  # restart_service at "request"
    grant(dev, "developer", client=world.a)  # non-production only
    for user in (consultant, dev):
        PersonCapability.objects.create(user=user, capability="restart_service", level="none")
    for user, env in ((consultant, "A1-stg"), (dev, "A1-prod")):
        with pytest.raises(PermissionDenied):
            verb_op(user, "restart", [env_target(world.envs[env])], key=f"{user.pk}{env}")
    with pytest.raises(ValidationError):  # outside the person's scope: the target is unknown
        verb_op(dev, "restart", [env_target(world.envs["B1-stg"])], key="out-of-scope")
    assert not Operation.objects.filter(action_type__startswith="core.service.").exists()


def test_a_mixed_target_set_counts_as_production(world):
    stg, prod = env_target(world.envs["A1-stg"]), env_target(world.envs["A1-prod"])
    assert needs_approval("core.service.restart", [stg, prod])
    assert needs_approval("core.service.restart", [{"type": "project", "id": world.a1.pk}])
    assert needs_approval(
        "core.service.restart", [{"type": "host", "id": 1}]
    )  # a server: never exempt
    assert not needs_approval("core.service.restart", [stg])
    assert needs_approval("noop.echo", [stg]) and not needs_approval("host.discover", [stg])


def test_a_shared_service_is_refused_naming_every_affected_environment(world):
    make_runtime(host(), "odoo-shared.service", [world.envs["A1-stg"], world.envs["B1-stg"]])
    admin = make_admin()
    with pytest.raises(ValidationError) as refused:
        verb_op(admin, "restart", [env_target(world.envs["A1-stg"])])
    text = str(refused.value)
    assert "A1-stg" in text and "B1-stg" in text and "A1-prod" not in text
    assert not Operation.objects.filter(
        action_type__startswith="core.service."
    ).exists()  # nothing was created, so nothing can be issued


def test_one_service_per_operation(world):
    make_runtime(host(), "a.service", [world.envs["A1-stg"]])
    make_runtime(host(), "b.service", [world.envs["A2-stg"]])
    with pytest.raises(ValidationError):
        verb_op(
            make_admin(),
            "restart",
            [env_target(world.envs["A1-stg"]), env_target(world.envs["A2-stg"])],
        )


def test_two_operations_on_one_service_cannot_both_hold_its_lease(world):
    resource = "service:1.odoo-a1.service"
    first, second = make_operation(), make_operation()
    assert leases.acquire(first, [resource], LEASE_TTL)[resource] >= 1
    with pytest.raises(leases.LeaseConflict):
        leases.acquire(second, [resource], LEASE_TTL)


def test_the_new_types_are_mutations_for_the_platform():
    for verb in ("restart", "start", "stop"):
        assert f"core.service.{verb}" not in tasks.OBSERVATION_TYPES  # fails closed: a mutation
        assert ACTIONS[f"core.service.{verb}"].capability == "restart_service"


def test_approval_id_zero_lets_only_an_operation_that_needs_none_run(world):
    from workflows.activities import _judge

    make_runtime(host(), "odoo-a1.service", [world.envs["A1-stg"]])
    make_runtime(host(), "odoo-a1p.service", [world.envs["A1-prod"]])
    admin = make_admin()
    free = verb_op(admin, "restart", [env_target(world.envs["A1-stg"])])
    guarded = verb_op(admin, "restart", [env_target(world.envs["A1-prod"])], key="k2")
    assert _judge(free, 0) == ""
    assert _judge(guarded, 0) == "unknown_approval"  # a forged id 0 changes nothing


@pytest.mark.parametrize(
    "isolation", ["unknown", None, "needs_separation", "same_project_not_approved"]
)
def test_a_service_that_is_not_own_counts_as_production(world, isolation):
    """Decision 0171 point 14 (review F1): only isolation `own` earns the non-production exemption.
    None stands for an empty `derived`."""
    runtime = make_runtime(host(), "odoo-a1.service", [world.envs["A1-stg"]], isolation or "own")
    if isolation is None:
        runtime.derived = {}
        runtime.save()
    target = [env_target(world.envs["A1-stg"])]
    assert needs_approval("core.service.restart", target)
    assert production_class("core.service.restart", target)
    dev = make_user("dev")
    grant(dev, "developer", environment=world.envs["A1-stg"])  # non-production level only
    shared = isolation in ("needs_separation", "same_project_not_approved")
    # a shared service: the reason is not a missing permission, so the person reads the reason
    if shared:
        with pytest.raises(ValidationError):
            verb_op(dev, "stop", target)
    else:  # they cannot do it themselves, so they ask for it
        asked = verb_op(dev, "stop", target)
        assert asked.state == S.WAITING_FOR_APPROVAL and getattr(asked, "is_request", False)
    if isolation in ("unknown", None):  # planned, so it waits for approval and the code
        assert verb_op(make_admin(), "stop", target, key="adm").state == S.WAITING_FOR_APPROVAL


def test_an_own_service_stays_non_production(world):
    make_runtime(host(), "odoo-a1.service", [world.envs["A1-stg"]], "own")
    assert not needs_approval("core.service.restart", [env_target(world.envs["A1-stg"])])


@pytest.mark.parametrize("state", [S.QUEUED, S.WAITING_FOR_APPROVAL])
def test_a_non_production_service_operation_can_be_canceled_wherever_it_waits(world, state):
    """Review F3: a plan revision sends a queued operation to waiting_for_approval, which nobody
    can approve when none is needed; the requester must still be able to end it."""
    from fleet.operations import decisions, services

    make_runtime(host(), "odoo-a1.service", [world.envs["A1-stg"]])
    dev = make_user("dev")
    grant(dev, "developer", environment=world.envs["A1-stg"])
    op = verb_op(dev, "restart", [env_target(world.envs["A1-stg"])])
    assert not needs_approval(op.action_type, op.targets)
    if state != op.state:
        op = services.transition(op, state)
    assert decisions.cancel(dev, op, "changed my mind").state == S.CANCELED


@pytest.mark.parametrize("verb", ["restart", "start", "stop"])
@pytest.mark.parametrize(
    "role, production, staging",
    [("administrator", 202, 202), ("operations", 202, 202), ("developer", 202, 202),
     ("functional_consultant", 202, 202)],
)  # fmt: skip
def test_who_may_ask_for_which_service_through_the_api(world, verb, role, production, staging):
    for env in ("A1-prod", "A1-stg", "B1-stg"):
        make_runtime(host(), f"odoo-{env.lower()}.service", [world.envs[env]])
    user = make_admin() if role == "administrator" else make_user(role)
    if role != "administrator":
        grant(user, role, client=world.a)
    unassigned = 202 if role == "administrator" else 400  # an unknown target, as for a wrong id
    for env, status in (("A1-prod", production), ("A1-stg", staging), ("B1-stg", unassigned)):
        before = Operation.objects.count()
        body = {"action_type": f"core.service.{verb}", "action_version": 1, "arguments": {},
                "targets": [env_target(world.envs[env])]}  # fmt: skip
        response = api_as(user).post(
            "/api/v1/models/operations.operation/", body, format="json",
            HTTP_IDEMPOTENCY_KEY=f"{verb}-{env}",
        )  # fmt: skip
        assert response.status_code == status, (env, response.content)
        assert Operation.objects.count() == before + (status == 202), env
        if status == 202:
            waits = env == "A1-prod" or role == "functional_consultant"
            assert (response.json()["state"] == "waiting_for_approval") == waits
        else:
            assert "B1" not in response.content.decode()
