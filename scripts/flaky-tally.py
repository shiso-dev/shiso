"""Failed tests counted per test id over JUnit XML files, as a Markdown table.

Usage: python scripts/flaky-tally.py <xml file or folder> [...]
CI adds one shard's table to the job summary. Over the downloaded artifacts of several runs
(`gh run download <run> -p "junit-*" -D runs/<run>`, then `flaky-tally.py runs`) the counts
show which tests fail now and then. Always exits 0: it reports, it does not gate.
"""

import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree


def tally(files: list[Path]) -> tuple[Counter[str], Counter[str], list[Path]]:
    """Failures, quarantined failures and unreadable files. One per test id per file."""
    failed: Counter[str] = Counter()
    quarantined: Counter[str] = Counter()
    unreadable = []
    for path in files:
        try:
            cases = list(ElementTree.parse(path).iter("testcase"))
        except (ElementTree.ParseError, OSError):
            unreadable.append(path)
            continue
        bad, held = set(), set()
        for case in cases:
            test = f"{case.get('classname')}::{case.get('name')}"
            if case.find("failure") is not None or case.find("error") is not None:
                bad.add(test)
            skipped = case.find("skipped")
            if skipped is not None and skipped.get("message") == "quarantine":
                held.add(test)
        failed.update(bad)
        quarantined.update(held)
    return failed, quarantined, unreadable


def main(args: list[str]) -> None:
    files = []
    for path in map(Path, args):
        files += sorted(path.rglob("*.xml")) if path.is_dir() else [path] * path.is_file()
    print("### Failed tests\n")
    if not files:
        print("No JUnit XML found.")
        return
    failed, quarantined, unreadable = tally(files)
    for path in unreadable:
        print(f"Unreadable: `{path.name}`\n")
    tests = sorted(failed | quarantined, key=lambda t: (-failed[t] - quarantined[t], t))
    if not tests:
        print(f"No test failed ({len(files)} files).")
        return
    print("| Test | Failed | Failed in quarantine |\n|---|---|---|")
    for test in tests:
        print(f"| `{test}` | {failed[test]} | {quarantined[test]} |")


if __name__ == "__main__":
    main(sys.argv[1:])
