"""CI's `plan` job: the kind of run, which shards the test job runs, and in a short run which files.

A short run (workflow_dispatch) takes the files somebody typed, in SHISO_QUICK_INPUT. They are
not trusted: only names of test files that exist here get through. A push to development of a commit
that already passed the full run on its ci/ branch is a repeat. Prints the job's outputs.
"""

import json
import math
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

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


def runs_of(sha: str) -> list[dict[str, Any]]:
    """The finished green runs of this workflow for one commit, as GitHub lists them."""
    api, repo = os.environ["GITHUB_API_URL"], os.environ["GITHUB_REPOSITORY"]
    request = urllib.request.Request(  # noqa: S310  # GitHub's own address, set by the runner
        f"{api}/repos/{repo}/actions/workflows/ci.yml/runs"
        f"?head_sha={sha}&event=push&status=success&per_page=100",
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}"},
    )
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
        runs: list[dict[str, Any]] = json.load(answer)["workflow_runs"]
    return runs


def already_green(runs: list[dict[str, Any]], sha: str) -> bool:
    """A pull request's run does not count: it tested the commit merged with another state."""
    return any(
        run["head_sha"] == sha
        and run["event"] == "push"
        and run["conclusion"] == "success"
        and run["head_branch"].startswith("ci/")
        for run in runs
    )


def is_repeat() -> bool:
    if (os.environ["GITHUB_EVENT_NAME"], os.environ.get("GITHUB_REF")) != (
        "push",
        "refs/heads/development",
    ):
        return False
    sha = os.environ["GITHUB_SHA"]
    try:
        return already_green(runs_of(sha), sha)
    except Exception as error:  # noqa: BLE001  # whatever goes wrong here, the full run starts
        print(f"::warning::Earlier runs are unknown, so all of it runs: {error}", file=sys.stderr)
        return False


def main() -> None:
    run = "full"
    if os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        run, plan = "quick", quick_plan(os.environ.get("SHISO_QUICK_INPUT", ""))
    else:
        plan = full_plan()
        run = "repeat" if is_repeat() else "full"
    print(f"run={run}\nshards={json.dumps(plan['shards'])}")
    print(f"total={plan['total']}\nfiles={plan['files']}")


if __name__ == "__main__":
    main()
