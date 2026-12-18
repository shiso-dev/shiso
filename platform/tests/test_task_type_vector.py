"""The agent and the platform share one task-type contract (R14, FL-15).

`docs/protocol/vectors/task-types.json` lists every task type with its mutation flag, and the
limits of `noop.marker`'s arguments. The Go registry (`agent/internal/taskrun`) asserts the same
file. Shape: {"types": [{"name": str, "mutation": bool}], "limits": {"noop.marker":
{"name_pattern": str, "max_sleep_ms": int}}}.
"""

import json
from pathlib import Path
from typing import Any

from fleet.agents.tasks import OBSERVATION_TYPES
from fleet.operations.actions import MARKER_NAME, MAX_SLEEP_MS

VECTOR = Path(__file__).resolve().parents[2] / "docs" / "protocol" / "vectors" / "task-types.json"


def _vector() -> dict[str, Any]:
    assert VECTOR.is_file(), "docs/protocol/vectors/task-types.json is missing"
    data: dict[str, Any] = json.loads(VECTOR.read_text("utf-8"))
    return data


def test_the_platform_observation_list_equals_the_vector() -> None:
    types = {t["name"]: t["mutation"] for t in _vector()["types"]}
    assert {n for n, mutation in types.items() if not mutation} == set(OBSERVATION_TYPES)


def test_the_vector_lists_each_type_once_with_a_flag() -> None:
    names = [t["name"] for t in _vector()["types"]]
    assert len(names) == len(set(names)) and names
    assert all(isinstance(t["mutation"], bool) for t in _vector()["types"])
    assert {"host.facts", "noop.marker", "core.service.restart"} <= set(names)


def test_the_marker_limits_equal_the_vector() -> None:
    limits = _vector()["limits"]["noop.marker"]
    assert limits["name_pattern"] == MARKER_NAME.pattern
    assert limits["max_sleep_ms"] == MAX_SLEEP_MS
