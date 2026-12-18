"""Helpers moved out of test_approvals.py (MOD1 part 4b)."""

from base.accounts.models import User
from base.tests.approvals_helpers import URL
from base.tests.invitations_grants_helpers import api_as
from fleet.operations.models import Operation


def approve(user: User, op: Operation, revision=1):
    return api_as(user).post(
        f"{URL}{op.pk}/actions/approve", {"plan_revision": revision}, format="json"
    )


def state(op: Operation) -> str:
    return Operation.objects.get(pk=op.pk).state
