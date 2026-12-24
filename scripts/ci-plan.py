"""CI's `plan` job: which shards the test job runs, and in a short run which files.

A short run (workflow_dispatch) takes the files somebody typed, in SHISO_QUICK_INPUT. They are
not trusted: only names of test files that exist here get through. Prints the job's outputs.
"""

import json
import math
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FULL_SHARDS = 14
QUICK_SHARDS = 3  # the most machines a short run takes
SECONDS_PER_SHARD = 600  # of recorded test time
# such a file is skipped by the test job's settings: it would pass with nothing tested
OWN_SETTINGS = re.compile(r'DJANGO_SETTINGS_MODULE"\) != "tests\.')


def full_plan() -> dict[str, object]:
    return {"shards": list(range(1, FULL_SHARDS + 1)), "total": FULL_SHARDS, "files": ""}


def quick_plan(typed: str, root: Path = ROOT) -> dict[str, object]:
    files = list(dict.fromkeys(typed.split()))
    if not files:
        sys.exit("::error::No test file was named: a short run needs platform/.../test_*.py files.")
    known = {p.relative_to(root).as_posix() for p in (root / "platform").rglob("test_*.py")}
    for name in files:
        if name not in known:
            sys.exit(f"::error::Not a test file of this repository: {name!r}")
        if OWN_SETTINGS.search((root / name).read_text(encoding="utf-8")):
            sys.exit(f"::error::{name} has settings of its own and runs only in the full run.")
    weights = json.loads((root / "platform/tests/shard_weights.json").read_text())
    # a file without a recorded time counts as platform/tests/shard.py counts it
    seconds = sum(weights.get(name, 20) for name in files)
    total = max(1, min(QUICK_SHARDS, len(files), math.ceil(seconds / SECONDS_PER_SHARD)))
    return {"shards": list(range(1, total + 1)), "total": total, "files": " ".join(files)}


def main() -> None:
    if os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        plan = quick_plan(os.environ.get("SHISO_QUICK_INPUT", ""))
    else:
        plan = full_plan()
    print(f"shards={json.dumps(plan['shards'])}\ntotal={plan['total']}\nfiles={plan['files']}")


if __name__ == "__main__":
    main()
