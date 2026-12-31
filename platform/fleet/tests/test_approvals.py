"""P13: approvals bound to a plan revision (real PostgreSQL)."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from base.accounts import permission_keys
from base.accounts import services as account_services
from base.accounts.authority import has_capability
from base.accounts.models import Role
from base.tests.approvals_helpers import CAP, URL, allow, events, grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
)
from base.tests.operations_helpers import body, client_target, env_target, post, project_target
from base.tracking import track
from fleet.operations import approvals, services
from fleet.operations.models import Approval, Operation

from .approvals_helpers import approve, state
from .operations_helpers import create

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_production_code(monkeypatch):
    """These tests are about approval mechanics, not the production code (own tests for that)."""
    monkeypatch.setattr(approvals, "involves_production", lambda operation: False)


# --- A12 -----------------------------------------------------------------------------------


def test_a12_an_administrator_approves_their_own_operation_with_an_explicit_call(world):
    admin = make_admin()
    api = api_as(admin)
    created = post(api, body(targets=[client_target(world.a)]))
    assert created.status_code == 202
    op = Operation.objects.get()
    assert created.json()["state"] == "waiting_for_approval"  # creating never approves
    assert Approval.objects.count() == 0
    assert approvals.current_valid_approval(op) is None

    response = approve(admin, op)
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["state"] == "queued"
    [shown] = data["approvals"]
    assert (shown["approver"], shown["plan_revision"], shown["valid"]) == (admin.pk, 1, True)
    assert shown["approved_at"] and shown["invalidated_at"] is None

    approval = Approval.objects.get()
    revision = op.plan_revisions.get()
    assert (approval.approver, approval.plan_revision, approval.plan_digest) == (
        admin,
        revision,
        revision.digest,
    )
    assert approval.expires_at - approval.approved_at == timedelta(hours=24)
    assert approvals.approval_is_valid(approval)
    assert approvals.current_valid_approval(op) == approval

    [event] = events("approval.granted")
    assert (event.actor, event.outcome, event.client_id) == (admin, "success", world.a.pk)
    assert (event.target_type, event.target_id) == ("operations.operation", str(op.pk))
    assert event.detail == {"plan_revision": 1}
    assert events("operation.created").get().actor == admin  # creator == approver


def test_approving_twice_is_idempotent_and_audited_once(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    assert approve(admin, op).status_code == 200
    again = approve(admin, op)
    assert again.status_code == 200
    assert len(again.json()["approvals"]) == 1
    assert Approval.objects.count() == 1
    assert events("approval.granted").count() == 1


# --- who may approve -------------------------------------------------------------------------


def test_a_user_without_the_approve_capability_is_denied_and_it_is_audited(world):
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)  # developer: approve_prod_change is "none"
    op = create(dev, [client_target(world.a)], "k")
    assert approve(dev, op).status_code == 403
    assert (state(op), Approval.objects.count()) == ("waiting_for_approval", 0)
    [event] = events("approval.denied")
    assert (event.actor, event.outcome) == (dev, "denied")


def test_the_approver_needs_the_capability_over_every_target(world):
    allow("developer")
    allow("operations", "none")
    user = make_user("both")
    grant(user, "developer", client=world.a)  # may approve for A only
    grant(user, "operations", client=world.b)  # sees B, may not approve there
    admin = make_admin()
    both = create(admin, [client_target(world.a), client_target(world.b)], "k1")
    only_a = create(admin, [client_target(world.a)], "k2")
    assert approve(user, both).status_code == 403  # visible (covered) but not allowed
    assert approve(user, only_a).status_code == 200
    assert (state(both), state(only_a)) == ("waiting_for_approval", "queued")


def test_an_out_of_scope_operation_is_404_not_403(world):
    allow("developer")
    outsider = make_user("outsider")
    grant(outsider, "developer", client=world.b)
    op = create(make_admin(), [client_target(world.a)], "k")
    assert approve(outsider, op).status_code == 404
    assert Approval.objects.count() == 0


def test_a_service_account_can_never_approve_even_if_its_role_and_owner_could(world):
    allow("developer")
    owner = make_admin()
    sa = account_services.create_service_account(owner, owner, "ci")
    account_services.create_grant(owner, sa, Role.objects.get(key="developer"), scope=world.a)
    op = create(owner, [client_target(world.a)], "k")
    response = approve(sa, op)
    assert response.status_code == 403
    assert not has_capability(sa, CAP, op.targets)
    assert Approval.objects.count() == 0


def test_an_administrator_without_mfa_cannot_approve(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    nomfa = make_user_without_two_step("nomfa")
    grant(nomfa, "administrator")  # no authenticator enrolled
    assert not has_capability(nomfa, CAP, op.targets)
    assert approve(nomfa, op).status_code == 404  # no authority at all, so not even visible
    assert Approval.objects.count() == 0


# --- request validation and states -------------------------------------------------------------


def test_only_the_latest_plan_revision_can_be_approved(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    approvals.revise_plan(admin, op, {"message": "changed"})
    assert approve(admin, op, revision=1).status_code == 409
    assert approve(admin, op, revision=3).status_code == 409
    assert Approval.objects.count() == 0
    assert approve(admin, op, revision=2).status_code == 200


@pytest.mark.parametrize("payload", [{}, {"plan_revision": "1"}, {"plan_revision": True}, []])
def test_a_malformed_revision_number_is_400(world, payload):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    response = api_as(admin).post(f"{URL}{op.pk}/actions/approve", payload, format="json")
    assert response.status_code == 400
    assert Approval.objects.count() == 0


def test_an_operation_that_is_not_waiting_cannot_be_approved(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    services.transition(op, "canceled")
    assert approve(admin, op).status_code == 409


# --- invalidation ----------------------------------------------------------------------------


def test_a_new_plan_revision_invalidates_the_earlier_approval(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    assert approve(admin, op).status_code == 200
    approval = Approval.objects.get()
    assert state(op) == "queued"

    revision = approvals.revise_plan(admin, op, {"message": "new plan"})
    assert revision.number == 2
    approval.refresh_from_db()
    assert approval.invalidated_at is not None
    assert approval.invalidation_reason == "plan_revised"
    assert not approvals.approval_is_valid(approval)
    assert approvals.current_valid_approval(op) is None
    assert state(op) == "waiting_for_approval"
    [event] = events("approval.invalidated")
    assert event.detail == {"plan_revision": 1, "reason": "plan_revised"}
    assert (event.actor, event.client_id) == (admin, world.a.pk)
    assert events("operation.plan_revised").get().detail == {"plan_revision": 2}

    detail = api_as(admin).get(f"{URL}{op.pk}").json()
    assert [(a["plan_revision"], a["valid"]) for a in detail["approvals"]] == [(1, False)]
    assert approve(admin, op, revision=2).status_code == 200  # a fresh explicit approval
    assert approvals.current_valid_approval(op).plan_revision.number == 2  # type: ignore[union-attr]
    assert Approval.objects.count() == 2


def test_an_unchanged_plan_creates_no_revision_and_keeps_the_approval(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k", message="same")
    approve(admin, op)
    assert approvals.revise_plan(admin, op, {"message": "same"}).number == 1
    assert op.plan_revisions.count() == 1
    assert approvals.current_valid_approval(op) is not None
    assert state(op) == "queued"


def test_only_the_principal_can_revise_and_arguments_are_revalidated(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    other = make_admin("other")
    with pytest.raises(PermissionDenied):
        approvals.revise_plan(other, op, {"message": "x"})
    with pytest.raises(ValidationError):
        approvals.revise_plan(admin, op, {"message": ""})
    assert op.plan_revisions.count() == 1
    services.transition(op, "canceled")
    with pytest.raises(approvals.OperationConflict):
        approvals.revise_plan(admin, op, {"message": "late"})


def test_revoking_the_approvers_grant_invalidates_the_approval_live(world):
    allow("developer")
    admin = make_admin()
    user = make_user("dev")
    g = grant(user, "developer", client=world.a)
    op = create(user, [client_target(world.a)], "k")
    assert approve(user, op).status_code == 200  # a non-administrator may self-approve too
    approval = Approval.objects.get()
    assert approvals.approval_is_valid(approval)

    account_services.revoke_grant(admin, g)
    approval = Approval.objects.get()  # fresh instance; nothing wrote to the row
    assert approval.invalidated_at is None
    assert not approvals.approval_is_valid(approval)
    assert approvals.current_valid_approval(op) is None
    detail = api_as(admin).get(f"{URL}{op.pk}").json()
    assert [(a["invalidated_at"], a["valid"]) for a in detail["approvals"]] == [(None, False)]


def test_losing_the_capability_by_reconfiguration_also_ends_the_approval(world):
    allow("developer")
    user = make_user("dev")
    grant(user, "developer", client=world.a)
    approve(user, create(user, [client_target(world.a)], "k"))
    approval = Approval.objects.get()
    assert approvals.approval_is_valid(approval)
    allow("developer", "none")
    assert not approvals.approval_is_valid(approval)


def test_an_expired_approval_is_invalid_and_can_be_replaced(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    approve(admin, op)
    approval = Approval.objects.get()
    assert approvals.approval_is_valid(approval, timezone.now() + timedelta(hours=23))
    assert not approvals.approval_is_valid(approval, timezone.now() + timedelta(hours=25))
    Approval.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    approval.refresh_from_db()
    assert not approvals.approval_is_valid(approval)
    assert approvals.current_valid_approval(op) is None

    assert approve(admin, op).status_code == 200  # approving again replaces the expired one
    old, new = Approval.objects.order_by("id")
    assert (old.invalidation_reason, new.invalidated_at) == ("expired", None)
    assert approvals.current_valid_approval(op) == new


# --- has_capability ---------------------------------------------------------------------------


def test_has_capability_follows_scope_and_the_configured_level(world):
    allow("developer")
    cap = has_capability
    a_client = client_target(world.a)
    a_project, a_env, b_client = (
        project_target(world.a1),
        env_target(world.envs["A1-prod"]),
        client_target(world.b),
    )

    admin = make_admin()
    assert cap(admin, CAP, [a_client, b_client])

    by_client = make_user("byclient")
    grant(by_client, "developer", client=world.a)
    assert cap(by_client, CAP, [a_client, a_project, a_env])  # a client grant covers its children
    assert not cap(by_client, CAP, [a_client, b_client])  # one uncovered target denies all

    by_project = make_user("byproject")
    grant(by_project, "developer", project=world.a1)
    assert cap(by_project, CAP, [a_project, a_env])
    assert not cap(by_project, CAP, [a_client])  # a project grant does not cover its client

    by_env = make_user("byenv")
    grant(by_env, "developer", environment=world.envs["A1-prod"])
    assert cap(by_env, CAP, [a_env])
    assert not cap(by_env, CAP, [a_project])
    assert not cap(by_env, CAP, [env_target(world.envs["A1-stg"])])


def test_has_capability_refuses_everything_that_is_not_clearly_covered(world):
    cap = has_capability
    allow("developer")
    admin, dev = make_admin(), make_user("dev")
    grant(dev, "developer", client=world.a)
    assert not cap(admin, CAP, [])
    assert not cap(admin, CAP, [{"type": "volume", "id": world.a.pk}])  # unknown type
    assert cap(
        admin, CAP, [{"type": "host", "id": 7}]
    )  # only an unscoped administrator covers a host
    assert not cap(dev, CAP, [{"type": "host", "id": 7}])
    assert not cap(dev, CAP, [{"type": "client", "id": 999_999}])  # nonexistent
    assert not cap(dev, CAP, [client_target(world.a), {"type": "client", "id": 999_999}])
    assert not cap(AnonymousUser(), CAP, [client_target(world.a)])  # type: ignore[arg-type]

    expired = make_user("expired")
    grant(expired, "administrator", expires_at=timezone.now() - timedelta(days=1))
    inactive = make_admin("inactive")
    inactive.is_active = False
    inactive.save()
    track(inactive, None)
    for user in (expired, inactive, make_user("nobody")):
        assert not cap(user, CAP, [client_target(world.a)])


def test_a_reconfigured_role_capability_level_takes_effect_immediately(world):
    cap = has_capability
    user = make_user("dev")
    grant(user, "developer", client=world.a)
    targets = [client_target(world.a)]
    assert not cap(user, CAP, targets)  # seeded: "No by default"
    allow("developer", "request")
    assert not cap(user, CAP, targets)  # request is not permission to approve
    allow("developer", "assigned")
    assert cap(user, CAP, targets)
    allow("developer", "all")
    assert cap(user, CAP, targets)  # still limited to the grant's scope
    assert not cap(user, CAP, [client_target(world.b)])
    allow("developer", "assigned_nonprod")
    assert not cap(user, CAP, targets)

    admin = make_admin()
    assert cap(admin, CAP, targets)
    allow("administrator", "none")  # an administrator's authority follows the configuration too
    assert not cap(admin, CAP, targets)
    # the same level on a different capability does not leak across
    assert not cap(user, permission_keys.OVERWRITE_PROD, targets)
