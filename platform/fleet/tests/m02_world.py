"""m02_world: the part that needs fleet (MOD1 part 4b)."""

from typing import Any

import pytest

from fleet.operations.models import OutboxEvent


@pytest.fixture
def reap() -> Any:
    """Terminate every workflow a test started (all START outbox rows), then it is tidy again."""
    yield
    from base.tests.outbox_helpers import run_async, temporal

    for event in OutboxEvent.objects.filter(kind=OutboxEvent.Kind.START_WORKFLOW):
        try:
            run_async(
                temporal().get_workflow_handle(event.payload["workflow_id"]).terminate("m02 gate")
            )
        except Exception:  # never started, or already closed
            pass
