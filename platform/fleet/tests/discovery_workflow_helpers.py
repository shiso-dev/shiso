"""Helpers moved out of test_discovery_workflow.py (MOD1 part 4b)."""

import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.db import connection

from base.tests.outbox_helpers import dispatch_once
from base.tests.outbox_helpers import workflow_ids as workflow_ids
from fleet.agents.models import Agent, AgentTask
from fleet.agents.tasks import record_result
from fleet.operations import services
from fleet.operations.models import Operation

from .outbox_helpers import workflow_id_of


@contextmanager
def answering(agent: Agent, answers: dict[str, dict[str, Any]]) -> Iterator[None]:
    """A thread that reports the three states of every pending task of the agent."""
    stop = threading.Event()

    def run() -> None:
        try:
            while not stop.is_set():
                for task in AgentTask.objects.filter(agent_id=agent.pk, state="pending"):
                    for seq, state in enumerate(("accepted", "started", "succeeded"), 1):
                        output = answers[task.type] if state == "succeeded" else None
                        body = {"task_id": str(task.pk), "state": state, "output": output,
                                "error_code": None, "journal_seq": seq}  # fmt: skip
                        record_result(Agent.objects.get(pk=agent.pk), str(task.pk), body)
                time.sleep(0.2)
        finally:
            connection.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=30)


def start_scan(admin: Any, agent: Agent, workflow_ids: list[str]) -> tuple[Operation, str]:
    operation, created = services.create_operation(
        admin, action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": agent.host_id}], idempotency_key=uuid.uuid4().hex,
    )  # fmt: skip
    assert created and operation.state == "queued"  # read only: no approval to wait for
    workflow_id = workflow_id_of(operation)
    workflow_ids.append(workflow_id)
    assert dispatch_once().returncode == 0
    return operation, workflow_id
