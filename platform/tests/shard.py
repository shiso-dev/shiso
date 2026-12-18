"""Opt-in CI shard: SHISO_SHARD=<index>/<total> keeps only this shard's test files. Off unless set.

Files, not tests, are the unit, so each file's fixtures and browser stay on one shard (like
`--dist loadfile`). Files are spread by their recorded run time in shard_weights.json, longest
first onto the lightest shard, so every shard ends at about the same time. A file missing from
the weights counts as DEFAULT_SECONDS; regenerate with scripts/shard-weights.py after a full run.
"""

import json
from pathlib import Path

import pytest

WEIGHTS = Path(__file__).with_name("shard_weights.json")
DEFAULT_SECONDS = 20.0


def assign(files: list[str], weights: dict[str, float], total: int) -> dict[str, int]:
    """File to shard index (1-based), longest file first onto the lightest shard."""
    loads = [0.0] * total
    owner: dict[str, int] = {}
    for name in sorted(files, key=lambda f: (-weights.get(f, DEFAULT_SECONDS), f)):
        lightest = loads.index(min(loads))
        loads[lightest] += weights.get(name, DEFAULT_SECONDS)
        owner[name] = lightest + 1
    return owner


def parse(spec: str) -> tuple[int, int]:
    index, total = (int(part) for part in spec.split("/"))
    if not 1 <= index <= total:
        raise pytest.UsageError(f"SHISO_SHARD={spec}: index must be 1..total")
    return index, total


class Shard:
    def __init__(self, spec: str) -> None:
        self.index, self.total = parse(spec)

    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        weights = json.loads(WEIGHTS.read_text()) if WEIGHTS.exists() else {}
        owner = assign(sorted({item.location[0] for item in items}), weights, self.total)
        keep = [item for item in items if owner[item.location[0]] == self.index]
        dropped = [item for item in items if owner[item.location[0]] != self.index]
        if dropped:
            config.hook.pytest_deselected(items=dropped)
            items[:] = keep
