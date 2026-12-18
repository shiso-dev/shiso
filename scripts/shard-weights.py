"""Write platform/tests/shard_weights.json from a full pytest log run with `--durations=0`.

Usage: python scripts/shard-weights.py <pytest log> [<more logs>...]
Sums setup, call and teardown seconds per test file. CI's shards (platform/tests/shard.py) read it.
"""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

LINE = re.compile(
    r"^\s*([\d.]+)s (?:setup|call|teardown)\s+(platform/(?:tests|[a-z]+/tests)/[^:\s]+\.py)::"
)
OUT = Path(__file__).resolve().parents[1] / "platform/tests/shard_weights.json"


def weights(lines: list[str]) -> dict[str, float]:
    seconds: dict[str, float] = defaultdict(float)
    for line in lines:
        if match := LINE.match(line):
            seconds[match[2]] += float(match[1])
    return {name: round(total, 1) for name, total in sorted(seconds.items())}


if __name__ == "__main__":
    found = weights([line for log in sys.argv[1:] for line in Path(log).read_text().splitlines()])
    if not found:
        sys.exit("no duration lines found; run pytest with --durations=0")
    OUT.write_text(json.dumps(found, indent=1) + "\n")
    print(f"{len(found)} files, {sum(found.values()) / 60:.0f} worker-minutes -> {OUT}")
