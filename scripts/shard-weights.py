"""Refresh platform/tests/shard_weights.json, which CI's shards read (platform/tests/shard.py).

Usage:
  python scripts/shard-weights.py --run <CI run id>   the JUnit XML of that run (needs `gh`)
  python scripts/shard-weights.py <file or folder>... JUnit XML, or pytest logs with --durations=0
Sums setup, call and teardown seconds per test file. Files that were not measured keep their weight,
deleted files are dropped. Give one run at a time: a re-run job's XML replaces the earlier one.
"""

import json
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree

LINE = re.compile(
    r"^\s*([\d.]+)s (?:setup|call|teardown)\s+(platform/(?:tests|[a-z]+/tests)/[^:\s]+\.py)::"
)
ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = "platform/tests/shard_weights.json"


def test_file(classname: str, root: Path) -> str | None:
    """`platform.tests.test_a.TestX` to platform/tests/test_a.py: JUnit names no file."""
    parts = classname.split(".")
    for end in range(len(parts), 0, -1):
        name = "/".join(parts[:end]) + ".py"
        if (root / name).is_file():
            return name
    return None


def junit_seconds(file: Path, root: Path) -> dict[str, float]:
    spent: dict[str, float] = defaultdict(float)
    for case in ElementTree.parse(file).iter("testcase"):
        if name := test_file(case.get("classname", ""), root):
            spent[name] += float(case.get("time", 0))
    return spent


def measure(paths: list[Path], root: Path = ROOT) -> dict[str, float]:
    seconds: dict[str, float] = defaultdict(float)
    # A file runs on one shard, so one XML; re-run jobs upload it again (junit-<shard>-<attempt>)
    attempts: dict[str, tuple[int, float]] = {}
    for path in paths:
        # in a folder, only the shards' own runs: the extra --ds runs would count files twice
        for file in sorted(path.rglob("shard-*.xml")) if path.is_dir() else [path]:
            if file.suffix == ".xml":
                attempt = re.search(r"junit-\d+-(\d+)$", file.parent.name)
                number = int(attempt[1]) if attempt else 1
                for name, total in junit_seconds(file, root).items():
                    if name not in attempts or number >= attempts[name][0]:
                        attempts[name] = (number, total)
                continue
            for line in file.read_text().splitlines():
                if match := LINE.match(line):
                    seconds[match[2]] += float(match[1])
    for name, (_, total) in attempts.items():
        seconds[name] += total
    return {name: round(total, 1) for name, total in sorted(seconds.items())}


def merge(
    old: dict[str, float], new: dict[str, float], root: Path = ROOT
) -> tuple[dict[str, float], list[str]]:
    """The new weights file, and the test files that still have no weight."""
    merged = {n: s for n, s in sorted((old | new).items()) if (root / n).is_file()}
    files = (p.relative_to(root).as_posix() for p in (root / "platform").rglob("test_*.py"))
    return merged, sorted(n for n in files if "/tests/" in n and n not in merged)


def main(args: list[str]) -> None:
    with tempfile.TemporaryDirectory() as downloaded:
        if args[:1] == ["--run"] and len(args) == 2:
            subprocess.run(
                ["gh", "run", "download", args[1], "-p", "junit-*", "-D", downloaded], check=True
            )
            args = [downloaded]
        found = measure([Path(arg) for arg in args])
    if not found:
        sys.exit("no timings found; give JUnit XML, a --durations=0 log or --run <id>")
    out = ROOT / WEIGHTS
    merged, unweighted = merge(json.loads(out.read_text()), found)
    out.write_text(json.dumps(merged, indent=1) + "\n")
    total = sum(merged.values()) / 60
    print(f"{len(found)} measured, {len(merged)} files, {total:.0f} worker-minutes -> {out}")
    for name in unweighted:
        print(f"no weight: {name}")


if __name__ == "__main__":
    main(sys.argv[1:])
