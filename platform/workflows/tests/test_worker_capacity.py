"""MR6 (OPS-3): worker slots come from a setting, and rescans queue behind people's operations.

Interface these tests fix:
- `settings.SHISO_WORKER_ACTIVITY_SLOTS` (int, env `SHISO_WORKER_ACTIVITY_SLOTS`) is the number of
  activity slots of the main worker, for both `max_concurrent_activities` and its thread pool;
  its default is above 8 (the measured value is set by the builder, see the brief);
- `Dispatcher._deliver` starts a `HostDiscoveryWorkflow` with a Temporal `Priority` whose key is
  larger (less urgent) than the one of an `OperationWorkflow` start, which keeps the default.
"""

from typing import Any

from django.conf import settings
from temporalio.common import Priority

from base.runner import worker
from fleet.operations.dispatch import Dispatcher
from fleet.operations.models import OutboxEvent
from workflows.tests.worker_fakes import FakeClient, run_serve

DEFAULT_KEY = 3  # Temporal's default priority key (1 most urgent .. 5)


def test_the_main_worker_takes_its_slots_from_the_setting(settings, monkeypatch):
    settings.SHISO_WORKER_ACTIVITY_SLOTS = 13  # type: ignore[misc,unused-ignore]
    (built,) = run_serve(worker, monkeypatch, FakeClient())
    assert built.kwargs["max_concurrent_activities"] == 13
    assert built.kwargs["activity_executor"]._max_workers == 13


def test_the_default_has_more_slots_than_the_old_fixed_eight():
    assert settings.SHISO_WORKER_ACTIVITY_SLOTS > 8  # type: ignore[misc,unused-ignore]


class StartRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def start_workflow(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append((args, kwargs))


def start(workflow_type: str) -> dict[str, Any]:
    dispatcher = Dispatcher()
    recorder = StartRecorder()
    dispatcher.client = recorder  # type: ignore[assignment]
    event = OutboxEvent(
        kind=OutboxEvent.Kind.START_WORKFLOW,
        payload={"operation_id": "1", "workflow_id": "w-1", "workflow_type": workflow_type},
    )
    assert dispatcher._deliver(event) == ""
    dispatcher.loop.close()
    (call,) = recorder.calls
    return call[1]


def key(kwargs: dict[str, Any]) -> int:
    priority = kwargs.get("priority") or Priority.default
    return priority.priority_key or DEFAULT_KEY


def test_a_scan_starts_with_a_lower_priority_than_an_operation():
    scan, operation = start("HostDiscoveryWorkflow"), start("OperationWorkflow")
    assert key(operation) == DEFAULT_KEY
    assert key(scan) > key(operation)
    assert key(scan) <= 5  # Temporal's least urgent key
