"""Helpers moved out of test_a5_steps.py (MOD1 part 4b)."""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

from fleet.agents.models import AgentTask
from fleet.operations import approvals
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation

from .outbox_helpers import make_operation as make_approved_operation


def approved_operation(admin: Any, target: Any) -> Operation:
    operation = make_approved_operation(admin, target)
    approvals.approve_operation(admin, operation, 1)
    return operation


def approved_step(admin: Any, target: Any, **step: Any) -> Operation:
    """An approved operation whose plan holds this one step."""
    effects = [{"effect": "agent_task", **step}]
    echo = replace(ACTIONS["noop.echo"], plan=lambda *_: effects)
    with patch.dict(ACTIONS, {"noop.echo": echo}):
        return approved_operation(admin, target)


def body(task: AgentTask, state: str, seq: int, **kw: Any) -> dict[str, Any]:
    return {
        "task_id": str(task.pk), "state": state, "output": kw.get("output"),
        "error_code": kw.get("error_code"), "journal_seq": seq,
    }  # fmt: skip
