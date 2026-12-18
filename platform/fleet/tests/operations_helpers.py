"""Helpers moved out of test_operations.py (MOD1 part 4b)."""

from typing import Any

from base.accounts.models import User
from fleet.operations import services
from fleet.operations.models import Operation


def create(user: User, targets: list[dict[str, Any]], key: str, message: str = "hi") -> Operation:
    op, _ = services.create_operation(
        user,
        action_type="noop.echo",
        action_version=1,
        targets=targets,
        arguments={"message": message},
        idempotency_key=key,
    )
    return op


def set_state(rows: Any, state: str, **fields: Any) -> None:
    """Change the state of operations in bulk. A queryset `update` sends no signal, so the stored
    status is recomputed here (the limit stated in docs/design/model-inheritance.md)."""
    from base.inheritance import recompute

    pks = list(rows.values_list("pk", flat=True))
    rows.update(state=state, **fields)
    recompute(Operation, pks)
