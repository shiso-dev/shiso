"""Helpers moved out of test_outbox.py (MOD1 part 4b)."""

import uuid

from base.accounts.models import User
from base.tenancy.models import Client as TenantClient
from fleet.operations import services
from fleet.operations.models import Operation, OutboxEvent

START, SIGNAL = OutboxEvent.Kind.START_WORKFLOW, OutboxEvent.Kind.APPROVAL_SIGNAL


def make_operation(admin: User, target: TenantClient, key: str | None = None) -> Operation:
    operation, created = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "client", "id": target.pk}],
        arguments={"message": "hi"},
        idempotency_key=key or uuid.uuid4().hex,
    )
    assert created
    return operation


def workflow_id_of(operation: Operation) -> str:
    return str(OutboxEvent.objects.get(operation=operation, kind=START).payload["workflow_id"])
