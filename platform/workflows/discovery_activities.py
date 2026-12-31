"""Activities of HostDiscoveryWorkflow: they open and close the scan; the tasks run through the
shared `run_agent_task`. Safe to repeat, like the others (`begin_scan` reuses the scan,
`close_scan` does nothing to a closed one)."""

import logging
from collections.abc import Callable
from typing import Any

from django.db import InterfaceError, OperationalError, transaction
from temporalio import activity

from base.runner import runs
from base.runner.errors import _db, _non_retryable
from discovery import rescan, scans
from discovery.models import Scan
from discovery.schedules import RESCAN
from fleet.operations import services
from fleet.operations.models import Operation
from workflows.activities import S, _lock

logger = logging.getLogger(__name__)


@activity.defn(name="begin_scan")
@_db
def begin_scan(operation_id: str) -> list[dict[str, Any]]:
    """queued -> running (once), open the scan and return its four steps."""
    with transaction.atomic():
        operation = _lock(operation_id)
        if operation.action_type != "host.discover":
            raise _non_retryable("not a discovery operation")
        if operation.state == S.QUEUED:
            operation = services.transition(operation, S.RUNNING)
        elif operation.state != S.RUNNING:
            raise _non_retryable(f"operation is {operation.state}, not queued")
        return scans.begin_scan(operation)


@activity.defn(name="close_scan")
@_db
def close_scan(operation_id: str, reason: str) -> str:
    """Ingest the four outputs, or record why there is no scan. Returns the scan's state.
    It is tried for as long as the database is away, so every other error has to end it here."""
    operation = Operation.objects.get(pk=operation_id)
    try:
        return scans.finish_scan(operation, reason)
    except Scan.DoesNotExist:
        return str(Scan.State.FAILED)  # `begin_scan` never got to open one
    except (OperationalError, InterfaceError):
        raise
    except Exception as exc:  # what an agent answered must not be tried for ever
        logger.warning("Operation %s: scan not read: %s", operation_id, type(exc).__name__)
        return scans.finish_scan(operation, "The answers of the server could not be read.")


@activity.defn(name="start_rescans")
@_db
def start_rescans() -> int:
    """The scheduled re-scan (decision 0045): returns how many scans it started. It is a good run
    only while its scans begin, else the alert about missed runs would never speak of them."""
    started = rescan.start_rescans()
    if rescan.held_up():
        logger.warning("Automatic scans wait to begin: does run_background_worker run?")
    else:
        runs.record(RESCAN.id)  # DAT-4: the last good run
    return started


ALL: list[Callable[..., Any]] = [begin_scan, close_scan, start_rescans]
