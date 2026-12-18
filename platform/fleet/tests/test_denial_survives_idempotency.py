"""A denied request with an Idempotency-Key still leaves its DENIED audit row (0133, 0147)."""

import pytest

from base.accounts.models import IdempotencyRecord
from base.audit.models import AuditEvent
from base.tests.approvals_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.mfa_helpers import clock, code_at
from base.tests.operations_helpers import client_target, env_target
from base.tests.production_approval_code_helpers import setup as setup

from .operations_helpers import create
from .production_approval_code_helpers import approve as approve

pytestmark = pytest.mark.django_db


def denied() -> int:
    return AuditEvent.objects.filter(action="approval.denied", outcome="denied").count()


def test_a_permission_denial_with_a_key_is_audited_once(world):
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")
    response = api_as(dev).post(
        f"/api/v1/models/operations.operation/{op.pk}/actions/approve",
        {"plan_revision": 1},
        format="json",
        HTTP_IDEMPOTENCY_KEY="k1",
    )
    assert response.status_code == 403
    assert denied() == 1
    assert IdempotencyRecord.objects.count() == 0


def test_a_wrong_code_with_a_key_is_audited_once_and_leaves_no_record(setup):  # noqa: F811
    admin, secret, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    with clock():
        response = approve(admin, op, key="approve-1", code="000000")
    assert response.status_code == 400
    assert denied() == 1
    assert IdempotencyRecord.objects.count() == 0


def test_a_wrong_code_without_a_key_is_still_audited_exactly_once(setup):  # noqa: F811
    admin, secret, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    with clock():
        assert approve(admin, op, key=None, code="000000").status_code == 400
    assert denied() == 1


def test_a_retry_with_the_same_key_and_a_valid_code_succeeds(setup):  # noqa: F811
    admin, secret, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    with clock():
        assert approve(admin, op, key="same", code="000000").status_code == 400
        response = approve(admin, op, key="same", code=code_at(secret))
    assert response.status_code == 200
    assert denied() == 1
    assert IdempotencyRecord.objects.count() == 1
