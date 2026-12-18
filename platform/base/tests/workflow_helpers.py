"""Helpers moved out of test_workflow.py (MOD1 part 4b)."""

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from base.audit.models import AuditEvent

from .environment import PLATFORM_DIR
from .outbox_helpers import dispatcher_env, run_async, temporal

HISTORIES = PLATFORM_DIR / "workflows" / "histories"


REJECTED = "workflow.signal_rejected"


@pytest.fixture
def start_worker() -> Iterator[Callable[[], subprocess.Popen[bytes]]]:
    procs: list[subprocess.Popen[bytes]] = []

    def start() -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            [sys.executable, "manage.py", "run_worker"],
            cwd=PLATFORM_DIR,
            env=dispatcher_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(proc)
        return proc

    yield start
    for proc in procs:
        proc.kill()
        proc.wait(timeout=30)


def wait_until(condition: Callable[[], Any], what: str, timeout: float = 90.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value:
            return value
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.3)


def phase(workflow_id: str) -> str | None:
    """The workflow's own view of itself (a query only a running worker can answer)."""
    try:
        handle = temporal().get_workflow_handle(workflow_id)
        return str(run_async(handle.query("phase", rpc_timeout=timedelta(seconds=5))))
    except Exception:  # no worker yet, or the server is restarting
        return None


def wait_phase(workflow_id: str, expected: str) -> None:
    wait_until(lambda: phase(workflow_id) == expected, f"phase {expected!r}")


def outcome(workflow_id: str) -> str:
    handle = temporal().get_workflow_handle(workflow_id)
    return str(run_async(asyncio.wait_for(handle.result(), 120)))


def activities_run(workflow_id: str) -> list[str]:
    handle = temporal().get_workflow_handle(workflow_id)
    history = run_async(handle.fetch_history())
    return [
        e.activity_task_scheduled_event_attributes.activity_type.name
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
    ]


def rejections() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=REJECTED).order_by("id"))


def record_history(workflow_id: str, name: str) -> None:
    if os.environ.get("SHISO_RECORD_HISTORIES"):
        history = run_async(temporal().get_workflow_handle(workflow_id).fetch_history())
        (HISTORIES / f"{name}.json").write_text(history.to_json() + "\n", encoding="utf-8")


FULL_RUN = ["load_authority", "begin_execution", "run_action", "finish"]
