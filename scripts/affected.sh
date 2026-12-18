#!/bin/sh
# Run the tests a change can reach (scripts/pick-tests.py), serially. Run inside the dev container.
# Usage: scripts/affected.sh [base]   (default origin/main)
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
picks="$(python3 "$root/scripts/pick-tests.py" "$@")"
[ -n "$picks" ] || { echo "nothing to run"; exit 0; }
[ "$picks" != FULL ] || { echo "FULL: run the whole suite (pytest -q -n 4 --dist loadfile)"; exit 0; }
cd "$root/platform"
# ids are relative to the repo root; pytest runs from platform/
echo "$picks" | sed 's|^platform/||' | xargs uv run pytest -q
