"""Regenerate and validate the API contract, failing if the checked-in schema is stale."""

import difflib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    committed = ROOT / "docs/api/openapi.json"
    with tempfile.TemporaryDirectory() as directory:
        generated = Path(directory) / "openapi.json"
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "platform/manage.py"),
                "spectacular",
                "--format",
                "openapi-json",
                "--validate",
                "--fail-on-warn",
                "--file",
                str(generated),
            ],
            cwd=ROOT,
        )
        if result.returncode:
            return result.returncode
        expected = committed.read_text(encoding="utf-8") if committed.exists() else ""
        actual = generated.read_text(encoding="utf-8")
    if actual == expected:
        print("OpenAPI schema is current.")
        return 0
    print("OpenAPI schema is stale. Regenerate docs/api/openapi.json with manage.py spectacular.")
    sys.stdout.writelines(
        difflib.unified_diff(
            expected.splitlines(keepends=True),
            actual.splitlines(keepends=True),
            fromfile="docs/api/openapi.json",
            tofile="generated",
        )
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
