"""Operations: durable records of requested work, with immutable plan revisions.

An operation is created once per (principal, action type, idempotency key); the database
enforces that. Its state moves only along `ALLOWED_TRANSITIONS` (see `services.transition`).
"""

from fleet.operations.models.approval import APPROVAL_LIFETIME, Approval, _default_approval_expiry
from fleet.operations.models.operation import Operation
from fleet.operations.models.operation_target import OperationTarget
from fleet.operations.models.outbox_event import OutboxEvent
from fleet.operations.models.plan_revision import PlanRevision
from fleet.operations.models.resource_fence import ResourceFence
from fleet.operations.models.resource_lease import ResourceLease

__all__ = [
    "APPROVAL_LIFETIME",
    "Approval",
    "Operation",
    "OperationTarget",
    "OutboxEvent",
    "PlanRevision",
    "ResourceFence",
    "ResourceLease",
    "_default_approval_expiry",
]
