"""Fail if a locked test file changed, vanished or was renamed (decision 0171 point 16).

Usage: check_locked_tests.py [--diff-base <commit>] [<lockfile>...]
No lock files given: every docs/evidence/locks/*.lock; finding none fails (decision 0182 point 5).
With --diff-base, also fail on newly added skip / xfail / skipif / .only markers in any test file
changed since <commit>.
To change a locked test legitimately, the orchestrator relocks it (docs/coding-guidelines.md).
"""

import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCKS = "docs/evidence/locks"
TEST_FILE = re.compile(r"^(platform/(.*/)?tests/.+|web/src/.+\.test\.tsx?)$")
MARKER = re.compile(
    r"\b(pytest\.mark\.(skip|skipif|xfail)|pytest\.(skip|xfail)\(|(it|test|describe)\.(skip|only))\b"
)


def check_lock(lockfile: Path) -> list[str]:
    problems = []
    for line in lockfile.read_text().splitlines():
        if not line.strip():
            continue
        digest, name = line.split("  ", 1)
        path = ROOT / name
        if not path.is_file():
            problems.append(f"missing: {name} ({lockfile.name}; deleted or renamed)")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            problems.append(f"changed: {name} ({lockfile.name})")
    return problems


def check_markers(base: str) -> list[str]:
    diff = subprocess.run(
        ["git", "diff", "-U0", "--diff-filter=AMR", base, "--", "."],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    ).stdout
    problems = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        elif line.startswith("+") and TEST_FILE.match(current) and MARKER.search(line):
            problems.append(f"new skip marker: {current}: {line[1:].strip()}")
    return problems


def main(argv: list[str]) -> int:
    base = None
    if argv[:1] == ["--diff-base"]:
        base, argv = argv[1], argv[2:]
    locks = [Path(a) for a in argv] or sorted((ROOT / LOCKS).glob("*.lock"))
    if not locks:
        print(f"no lock files found (looked in {LOCKS}); the check must not pass without locks")
        return 1
    problems = [p for lockfile in locks for p in check_lock(lockfile)]
    if base:
        problems += check_markers(base)
    print("\n".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
