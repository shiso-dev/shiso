"""Outbox dispatcher: the only module of `fleet` that imports temporalio.

Never import it from web or API code. temporalio's native runtime can crash with SIGSEGV during
interpreter shutdown (docs/evidence/readiness-sigsegv.md);
`test_web_process_does_not_load_temporalio`
keeps it out of the web process. Delivery state lives in `OutboxEvent`, never in an exit code.

Policies (temporalio 1.34.0, `temporalio/common.py`): `WorkflowIDConflictPolicy.USE_EXISTING` (a
start for an ID that is running returns that run) and `WorkflowIDReusePolicy.REJECT_DUPLICATE` (a
start for an ID that already ran and closed raises `WorkflowAlreadyStartedError`). They are passed
as `id_conflict_policy=` and `id_reuse_policy=` to `Client.start_workflow`
(`temporalio/client/_client.py`) because the SDK defaults are UNSPECIFIED and ALLOW_DUPLICATE,
which could run an operation twice. A retry (decision 0136) is a new run under a new ID
(`...:attempt-<n>`), so REJECT_DUPLICATE still protects every ID.
"""

import asyncio
import logging
import random
import signal
import threading
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import InterfaceError, OperationalError, connections, transaction
from django.utils import timezone
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import Priority, WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from base.audit.redaction import scrub_error_text
from base.runner.names import BACKGROUND
from base.runner.queues import BACKGROUND_QUEUE, CONNECT_TIMEOUT
from base.runner.queues import TASK_QUEUE as TASK_QUEUE
from fleet.operations.models import OutboxEvent

logger = logging.getLogger(__name__)

WORKFLOW_TYPE = "OperationWorkflow"  # workflows/operation.py
# Less urgent than the default key 3 (1 most urgent .. 5): scans queue behind people's operations.
WORKFLOW_PRIORITY = {"HostDiscoveryWorkflow": Priority(priority_key=4)}
APPROVE_SIGNAL = "approve"
CANCEL_SIGNAL = "cancel_operation"
RPC_TIMEOUT = timedelta(seconds=10)
POLL_INTERVAL = 1.0  # seconds between polls of an empty outbox
MAX_BACKOFF = 300.0  # seconds
CLOSED_ID_NOTE = "workflow id already used by a closed run; start not repeated"


def backoff(attempts: int) -> timedelta:
    """Exponential from 2 s, capped at 5 minutes, with jitter so retries do not synchronise."""
    return timedelta(seconds=min(MAX_BACKOFF, 2.0 ** min(attempts, 20)) * random.uniform(0.5, 1.0))


class Dispatcher:
    def __init__(self) -> None:
        # One client per process, bound to one event loop that every call runs on.
        self.loop = asyncio.new_event_loop()
        self.client: Client | None = None
        self.stop = threading.Event()

    def connect(self) -> None:
        """Reach Temporal and send nothing (`run_dispatcher --check`)."""
        self._client()

    def _client(self) -> Client:
        if self.client is None:
            self.client = self.loop.run_until_complete(
                asyncio.wait_for(
                    Client.connect(
                        settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE
                    ),
                    CONNECT_TIMEOUT,
                )
            )
        return self.client

    def _deliver(self, event: OutboxEvent) -> str:
        """Send the event; return a note when it was resolved instead of sent, else ''."""
        client = self._client()
        payload: dict[str, Any] = event.payload
        run = self.loop.run_until_complete
        if event.kind == OutboxEvent.Kind.START_WORKFLOW:
            workflow_type = payload.get("workflow_type", WORKFLOW_TYPE)  # older events: no type
            background = payload.get("queue") == BACKGROUND
            try:
                run(
                    client.start_workflow(
                        workflow_type,
                        payload["operation_id"],
                        id=payload["workflow_id"],
                        task_queue=BACKGROUND_QUEUE if background else TASK_QUEUE,
                        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                        priority=WORKFLOW_PRIORITY.get(workflow_type, Priority.default),
                        rpc_timeout=RPC_TIMEOUT,
                    )
                )
            except WorkflowAlreadyStartedError:
                return CLOSED_ID_NOTE  # the operation's workflow already ran: never start another
            return ""
        handle = client.get_workflow_handle(payload["workflow_id"])
        name, message = (
            APPROVE_SIGNAL,
            {
                "operation_id": payload["operation_id"],
                "approval_id": payload.get("approval_id"),
                "event_id": event.pk,  # lets the workflow ignore a repeated delivery
            },
        )
        if event.kind == OutboxEvent.Kind.CANCEL_SIGNAL:
            name, message = CANCEL_SIGNAL, {"operation_id": payload["operation_id"]}
        try:
            run(handle.signal(name, message, rpc_timeout=RPC_TIMEOUT))
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
            # Not found: the start has not been delivered yet (retry), or the run already closed.
            described = run(handle.describe(rpc_timeout=RPC_TIMEOUT))  # NOT_FOUND here: retry
            if described.status == WorkflowExecutionStatus.RUNNING:
                raise
            return "workflow already closed; signal not delivered"
        return ""

    def step(self) -> bool:
        """Deliver the oldest due event in its own transaction; False when there is nothing to do
        (or Temporal is unreachable), so the caller waits instead of hammering it.

        The row lock (SKIP LOCKED) keeps a second dispatcher off this event. Committing after each
        acknowledgment means a kill replays at most the one event that was in flight.
        """
        with transaction.atomic():
            event = (
                OutboxEvent.objects.select_for_update(skip_locked=True)
                .filter(delivered_at=None, next_attempt_at__lte=timezone.now())
                .order_by("id")
                .first()
            )
            if event is None:
                return False
            try:
                event.note = self._deliver(event)
            except Exception as exc:
                event.attempts += 1
                event.last_error = scrub_error_text(f"{type(exc).__name__}: {exc}")[:300]
                event.next_attempt_at = timezone.now() + backoff(event.attempts)
                logger.warning("outbox event %s not delivered: %s", event.pk, event.last_error)
            else:
                event.delivered_at = timezone.now()
            event.save()
            return self.client is not None

    def run(self, *, once: bool) -> None:
        if not once:  # SIGTERM/SIGINT finish the event in flight, then leave the loop
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: self.stop.set())
        while not self.stop.is_set():
            try:
                delivered = self.step()
            except (OperationalError, InterfaceError) as exc:  # PostgreSQL is away: wait for it
                if once:
                    raise
                logger.warning("the outbox cannot be read: %s", scrub_error_text(str(exc))[:300])
                connections.close_all()  # the next step connects again
                delivered = False
            if not delivered:
                if once:
                    break
                self.stop.wait(POLL_INTERVAL)
