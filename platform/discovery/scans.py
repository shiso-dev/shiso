"""A scan's life: opened when the workflow starts, closed with the four outputs or a reason.

Called by the workflow activities (`workflows/discovery_activities.py`). Nothing here talks to a
host: the four tasks are issued and awaited by `fleet.agents.steps`, and their results are read back
from the database (decision 0019).
"""

from typing import Any

from django.db import transaction
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.redaction import scrub_error_text
from discovery.ingest import ingest
from discovery.models import Scan
from fleet.agents import protocol
from fleet.agents.models import AgentTask, Host
from fleet.operations.models import Operation

TASK_TYPES = ("discover.systemd", "discover.compose", "discover.odoo_files", "discover.edge")
MAX_REASON = 300


def _schema(task_type: str) -> str:
    return f"discover-{task_type.removeprefix('discover.').replace('_', '-')}-output.json"


def scan_steps(operation: Operation) -> list[dict[str, Any]]:
    """The four steps of a scan, in order: `Action.steps` of `host.discover`."""
    host_id = operation.targets[0]["id"]
    return [
        {"step_id": f"step-{i}", "task_type": t, "args": {}, "resource": f"host:{host_id}",
         "host_id": host_id}
        for i, t in enumerate(TASK_TYPES, 1)
    ]  # fmt: skip


def begin_scan(operation: Operation) -> list[dict[str, Any]]:
    """Open the scan (once) and return its steps, for `run_agent_task`."""
    host = Host.objects.get(pk=operation.targets[0]["id"])
    Scan.objects.get_or_create(operation=operation, defaults={"host": host})
    return scan_steps(operation)


def _outputs(operation: Operation) -> tuple[dict[str, dict[str, Any]], str]:
    outputs: dict[str, dict[str, Any]] = {}
    for t in TASK_TYPES:
        task = AgentTask.objects.filter(operation=operation, type=t).first()
        result = task.results.filter(state=AgentTask.State.SUCCEEDED).first() if task else None
        if result is None or not isinstance(result.output, dict):
            return {}, f"{t} has no result"
        problem = protocol.schema_problem(_schema(t), result.output)
        if problem:
            return {}, f"{t} output breaks its schema: {problem}"
        outputs[t] = result.output
    return outputs, ""


@transaction.atomic
def finish_scan(operation: Operation, reason: str) -> str:
    """Close the scan: ingest the outputs when `reason` is empty. Returns the scan's state.
    Repeating the call changes nothing."""
    scan = Scan.objects.select_for_update().get(operation=operation)
    if scan.state != Scan.State.RUNNING:
        return str(scan.state)
    outputs: dict[str, dict[str, Any]] = {}
    if not reason:
        outputs, reason = _outputs(operation)
    if reason:
        scan.state, scan.reason = Scan.State.FAILED, scrub_error_text(reason)[:MAX_REASON]
        scan.finished_at = timezone.now()
        scan.save()
        detail = {"scan_id": scan.pk, "reason": scan.reason}
        audit.record(system_actor(), "discovery.scan_failed", scan, detail=detail)
        return str(scan.state)
    ingest(scan, outputs)
    Operation.objects.filter(pk=operation.pk).update(
        result={"scan_id": scan.pk, "partial": scan.partial, "summary": scan.summary}
    )
    detail = {"scan_id": scan.pk, "partial": scan.partial}
    audit.record(system_actor(), "discovery.scan_recorded", scan, detail=detail)
    return str(scan.state)
