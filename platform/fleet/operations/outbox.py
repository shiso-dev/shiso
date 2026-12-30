"""Writing outbox events. Web-side code: it must never import temporalio (see
fleet.operations.dispatch).

Callers hold the surrounding transaction, so an event exists if and only if its change committed.
"""

from base.accounts.services import is_system_actor
from base.runner.names import BACKGROUND
from base.tenancy.models import PartnerInstallation
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Approval, Operation, OutboxEvent


def installation_id() -> str:
    # get_or_create, not a plain get: the migration seeds the row, but a flushed test database or a
    # restored dump may not have it. The single-row constraint makes a concurrent create safe.
    installation, _ = PartnerInstallation.objects.get_or_create(
        singleton=True, defaults={"name": "SHISO"}
    )
    return str(installation.id)


def workflow_id(operation: Operation, attempt: int = 1) -> str:
    base = f"operation:{installation_id()}:{operation.pk}"
    return base if attempt == 1 else f"{base}:attempt-{attempt}"  # a retry is a new run


def enqueue_start(operation: Operation, attempt: int = 1) -> OutboxEvent:
    """The stored principal decides the queue, so a retry goes the same way: what the system actor
    started runs in the background, everything else on the main queue (no `queue` in the event)."""
    return OutboxEvent.objects.create(
        kind=OutboxEvent.Kind.START_WORKFLOW,
        operation=operation,
        payload={
            "operation_id": str(operation.pk),
            "workflow_id": workflow_id(operation, attempt),
            "workflow_type": ACTIONS[operation.action_type].workflow,
            **({"attempt": attempt} if attempt > 1 else {}),  # the first run keeps its old shape
            **({"queue": BACKGROUND} if is_system_actor(operation.principal) else {}),
        },
    )


def latest_start(operation: Operation) -> OutboxEvent:
    """The start event of the newest run: the workflow every later signal belongs to."""
    return OutboxEvent.objects.filter(
        operation=operation, kind=OutboxEvent.Kind.START_WORKFLOW
    ).latest("id")


def enqueue_approval_signal(operation: Operation, approval: Approval | None) -> OutboxEvent:
    """`approval` None is the signal of an operation that needs none (id 0; `_judge` checks it)."""
    # Reuse the ID the start event fixed: recomputing it would silently change if the
    # installation row were ever recreated, and the signal would never reach the workflow.
    start = latest_start(operation)
    return OutboxEvent.objects.create(
        kind=OutboxEvent.Kind.APPROVAL_SIGNAL,
        operation=operation,
        payload={
            "operation_id": str(operation.pk),
            "approval_id": approval.pk if approval else 0,
            "workflow_id": start.payload["workflow_id"],
        },
    )


def signal_pending(approval: Approval) -> bool:
    """This approval's signal to the newest run is still to be delivered."""
    return OutboxEvent.objects.filter(
        operation_id=approval.operation_id,
        kind=OutboxEvent.Kind.APPROVAL_SIGNAL,
        delivered_at=None,
        payload__approval_id=approval.pk,
        payload__workflow_id=latest_start(approval.operation).payload["workflow_id"],
    ).exists()


def enqueue_cancel_signal(operation: Operation) -> OutboxEvent:
    """IDs only: the workflow reloads the operation and ends only if the database says canceled."""
    return OutboxEvent.objects.create(
        kind=OutboxEvent.Kind.CANCEL_SIGNAL,
        operation=operation,
        payload={
            "operation_id": str(operation.pk),
            "workflow_id": latest_start(operation).payload["workflow_id"],
        },
    )
