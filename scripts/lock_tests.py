"""Write `sha256  path` lines for the given test files (decision 0171 point 16).

Usage: lock_tests.py <lockfile> <path>...
The orchestrator runs this from the test author's report and commits the lock file
under docs/evidence/locks/<packet>.lock.
"""

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    lines = []
    for name in sorted(
        {(ROOT / arg).resolve().relative_to(ROOT.resolve()).as_posix() for arg in argv[1:]}
    ):
        digest = hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        lines.append(f"{digest}  {name}")
    lockfile = Path(argv[0])
    lockfile.parent.mkdir(parents=True, exist_ok=True)
    lockfile.write_text("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
