"""Approving a production operation needs a fresh two-step code, trusted browser or not (0147)."""

from typing import Any

import pytest

from base.accounts.models import RoleCapability
from base.audit.models import AuditEvent
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import (
    api_as,
    make_user_without_two_step,
    require_mfa_for,
)
from base.tests.mfa_helpers import clock, code_at
from base.tests.operations_helpers import env_target
from base.tests.production_approval_code_helpers import setup as setup
from fleet.operations.models import Approval

from .operations_helpers import create
from .production_approval_code_helpers import approve

pytestmark = pytest.mark.django_db
KEY: dict[str, Any] = {"HTTP_IDEMPOTENCY_KEY": "approve-1"}


def test_production_without_a_code_is_refused_and_writes_no_approval(setup):
    admin, _, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    response = approve(admin, op)
    assert response.status_code == 400
    assert "code" in response.json()
    assert Approval.objects.count() == 0


def test_a_wrong_code_is_refused_audited_and_writes_no_approval(setup):
    admin, secret, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    with clock():
        # no key: with a key the idempotency wrapper rolls the denial row back (reported)
        response = approve(admin, op, key=None, code="000000")
    assert response.status_code == 400
    assert response.json()["code"]
    assert Approval.objects.count() == 0
    assert AuditEvent.objects.filter(action="approval.denied", actor=admin).count() == 1


def test_a_right_code_approves_and_a_retry_with_a_new_key_is_not_a_replayed_400(setup):
    admin, secret, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    with clock():
        assert approve(admin, op, key="same").status_code == 400  # no code yet
        response = approve(admin, op, key="same", code=code_at(secret))
    # the 400 was not remembered under the key, so the same key with the code runs afresh
    assert response.status_code == 200, response.content
    assert Approval.objects.count() == 1


@pytest.mark.parametrize("extra", [{}, {"code": "123456"}])
def test_somebody_without_two_step_sign_in_reads_that_it_comes_first(setup, extra):
    admin, _, world = setup
    require_mfa_for("administrator")
    ops = make_user_without_two_step("ops")
    grant(ops, "operations", client=world.a)
    RoleCapability.objects.filter(
        role__key="operations", capability="approve_prod_change"
    ).update(level="all")  # fmt: skip
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    response = approve(ops, op, **extra)
    assert response.status_code == 400
    assert response.json() == {"code": ["Set up two-step sign-in first."]}
    assert Approval.objects.count() == 0


def test_a_project_holding_production_counts_as_production(setup):
    admin, _, world = setup
    op = create(admin, [{"type": "project", "id": world.a1.pk}], "k")
    assert approve(admin, op).status_code == 400


def test_a_client_holding_production_counts_as_production(setup):
    # A client-wide operation reaches the client's production environments too.
    admin, _, world = setup
    op = create(admin, [{"type": "client", "id": world.a.pk}], "k-client")
    assert approve(admin, op).status_code == 400


def test_the_trusted_browser_cookie_does_not_replace_the_code(setup):
    admin, _, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    api = api_as(admin)
    api.cookies["mfa_trusted"] = "1"  # allauth's trust cookie name is not consulted at all
    response = api.post(
        f"/api/v1/models/operations.operation/{op.pk}/actions/approve",
        {"plan_revision": 1},
        format="json",
        **KEY,
    )
    assert response.status_code == 400
    assert Approval.objects.count() == 0


def test_a_staging_approval_needs_no_code(setup):
    admin, _, world = setup
    op = create(admin, [env_target(world.envs["A1-stg"])], "k")
    assert approve(admin, op).status_code == 200
    assert Approval.objects.count() == 1
