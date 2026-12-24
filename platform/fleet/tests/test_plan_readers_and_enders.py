"""Who reads a plan and who ends a rejected operation: nobody approves without seeing the plan, and
an operation whose requester left does not stay in the list for ever."""

from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.permission_surface_helpers import principal
from fleet.agents.models import AgentTaskResult
from fleet.operations import services
from fleet.operations.models import Operation

from .read_operations_helpers import read_operation as read_operation

pytestmark = pytest.mark.django_db
PLAN = {"latest_plan", "plan_identifiers"}
ROLES = ("administrator", "developer", "functional_consultant")
APPROVE, LOGS, VIEW = "approve_prod_change", "view_logs", "view_inventory"


def url(operation: Operation, action: str = "") -> str:
    found = f"/api/v1/models/operations.operation/{operation.pk}"
    return f"{found}/actions/{action}" if action else found


def of(role: str, client: Any, name: str) -> User:
    """A person with this role for one client (an administrator has every client)."""
    if role == "administrator":
        return make_admin(name)
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client=client)
    return user


def release_manager(
    client: Any, name: str = "release", logs: str = "none", approve: str = "assigned"
) -> User:
    """A role that a partner made: it sees and approves for this client and reads no logs."""
    role, _ = Role.objects.get_or_create(key="release_manager", defaults={"name": "Releases"})
    for capability, level in ((VIEW, "assigned"), (APPROVE, approve), (LOGS, logs)):
        RoleCapability.objects.update_or_create(
            role=role, capability=capability, defaults={"level": level}
        )
    return of("release_manager", client, name)


# ---------------------------------------------------------------------------- the plan
@pytest.mark.parametrize("logs", ["none", "sanitized"])
def test_whoever_may_approve_reads_the_plan_but_no_result(world, read_operation, logs):
    _, operation, _ = read_operation
    person = api_as(release_manager(world.a, logs=logs))
    data = person.get(url(operation)).json()
    assert data["actions"]["approve"]["allowed"]
    assert data["latest_plan"]["content"]["arguments"] == {"message": "hello"}
    assert data["plan_identifiers"]["digest"] == data["latest_plan"]["digest"]
    assert "result" not in data
    assert ("steps" in data) is (logs == "sanitized")
    form = str(person.get("/api/v1/views/operations.Operation").json()["form"])
    assert "latest_plan" in form and "plan_identifiers" in form
    Operation.objects.filter(pk=operation.pk).update(state="succeeded")
    assert "latest_plan" in person.get(url(operation)).json()  # what they approved


def test_approving_for_a_part_of_the_targets_or_for_another_client_shows_no_plan(
    world, read_operation
):
    _, operation, _ = read_operation
    assert api_as(release_manager(world.b, "other")).get(url(operation)).status_code == 404
    person = release_manager(world.a)
    operation.targets.append({"type": "environment", "id": world.envs["B1-stg"].pk})
    operation.save()
    data = api_as(person).get(url(operation)).json()
    assert not PLAN & data.keys()


def test_a_role_that_only_asks_for_approval_reads_no_plan(world, read_operation):
    _, operation, _ = read_operation
    person = api_as(release_manager(world.a, approve="request"))
    assert not PLAN & person.get(url(operation)).json().keys()


def test_whoever_asked_reads_the_plan_while_the_operation_is_in_reach(world, read_operation):
    _, operation, _ = read_operation
    consultant = of("functional_consultant", world.a, "asker")
    assert not PLAN & api_as(consultant).get(url(operation)).json().keys()
    Operation.objects.filter(pk=operation.pk).update(principal=consultant)
    data = api_as(consultant).get(url(operation)).json()
    assert data["latest_plan"]["number"] == 1 and "result" not in data
    Grant.objects.filter(user=consultant).delete()
    assert api_as(consultant).get(url(operation)).status_code == 404


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("role", ROLES)
def test_the_roles_shiso_brings_read_what_they_read_before(world, read_operation, role, own):
    _, operation, _ = read_operation
    r = api_as(of(role, world.a if own else world.b, "reader")).get(url(operation))
    if role != "administrator" and not own:
        assert r.status_code == 404
        return
    assert (r.json().keys() >= PLAN) is (role != "functional_consultant")


# ------------------------------------------------------------------- ending a rejected operation
def cancel(user: User, operation: Operation) -> Any:
    return api_as(user).post(url(operation, "cancel"), {"reason": "Ali has left"}, format="json")


@pytest.fixture
def rejected(world, read_operation):
    """Asked for by a developer who has left since, and rejected."""
    _, operation, _ = read_operation
    gone = principal(world, "developer")
    Operation.objects.filter(pk=operation.pk).update(state="rejected", principal=gone)
    User.objects.filter(pk=gone.pk).update(is_active=False)
    operation.refresh_from_db()
    return operation


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("role", ROLES)
def test_only_an_administrator_ends_somebody_else_s_rejected_operation(world, rejected, role, own):
    person = of(role, world.a if own else world.b, "ender")
    r = cancel(person, rejected)
    rejected.refresh_from_db()
    if role != "administrator":
        assert r.status_code == (403 if own else 404)
        assert rejected.state == "rejected"
        return
    assert r.status_code == 200, r.content
    assert rejected.state == "canceled"
    event = AuditEvent.objects.get(action="operation.canceled", target_id=str(rejected.pk))
    assert event.actor == person and event.detail["reason"] == "Ali has left"
    history = api_as(person).get(f"/api/v1/operations/{rejected.pk}/audit-events")
    assert "operation.canceled" in history.content.decode()


def test_the_button_says_who_may(world, rejected):
    for role, allowed in (("administrator", True), ("developer", False)):
        actions = api_as(of(role, world.a, role)).get(url(rejected)).json()["actions"]
        assert actions["cancel"]["allowed"] is allowed, role


@pytest.mark.parametrize("state", ["waiting_for_approval", "queued", "requested", "running"])
def test_an_administrator_ends_nothing_else_of_somebody_else(world, rejected, state):
    Operation.objects.filter(pk=rejected.pk).update(state=state)
    assert cancel(make_admin("ender"), rejected).status_code == 403
    rejected.refresh_from_db()
    assert rejected.state == state


def test_a_reason_is_needed_here_too(world, rejected):
    r = api_as(make_admin("ender")).post(url(rejected, "cancel"), {"reason": " "}, format="json")
    assert r.status_code == 400


# ------------------------------------------------------------- how far a cancelled operation got
@pytest.mark.parametrize(
    ("state", "approval", "ran", "passed"),
    [
        ("requested", None, False, False),
        ("waiting_for_approval", None, False, False),
        ("waiting_for_approval", "plan_revised", False, False),
        ("rejected", "rejected", False, False),
        ("queued", None, False, False),  # nobody had to approve it, and it did not run
        ("queued", "", False, True),
        ("canceling", "", True, True),
        ("canceling", None, True, True),  # nobody had to approve it, but it ran
    ],
)
def test_a_cancelled_operation_says_whether_it_got_past_its_approval(
    read_operation, state, approval, ran, passed
):
    """`approval`: why it no longer counts; empty: it does, None: there was none."""
    admin, operation, task = read_operation
    if approval is None:
        operation.approvals.all().delete()
    elif approval:
        operation.approvals.update(invalidated_at=timezone.now(), invalidation_reason=approval)
    if not ran:
        AgentTaskResult.objects.all().delete()
        task.delete()
    Operation.objects.filter(pk=operation.pk).update(state=state)
    if state == "canceling":  # its job ended
        services.transition(operation, "canceled")
    else:
        assert cancel(admin, operation).status_code == 200
    data = api_as(admin).get(url(operation)).json()
    assert (data["status"], data["passed_approval"]) == ("Cancelled", passed)
