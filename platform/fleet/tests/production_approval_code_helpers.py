"""Helpers moved out of test_production_approval_code.py (MOD1 part 4b)."""

from typing import Any

from base.tests.invitations_grants_helpers import api_as
from fleet.operations.models import Operation


def approve(admin, op: Operation, key: str | None = "approve-1", **extra):
    headers: dict[str, Any] = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
    return api_as(admin).post(
        f"/api/v1/models/operations.operation/{op.pk}/actions/approve",
        {"plan_revision": 1, **extra},
        format="json",
        **headers,
    )
