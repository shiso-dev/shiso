"""Parsing logic of scripts/check_licenses.py (the P05 license gate)."""

import importlib.util
from pathlib import Path
from types import ModuleType


def _load() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "check_licenses.py"
    spec = importlib.util.spec_from_file_location("check_licenses", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cl = _load()

PYPROJECT = {
    "project": {"dependencies": ["Django>=5.2,<5.3", "psycopg[binary]>=3.3", "new_pkg==1"]},
    "dependency-groups": {"dev": ["pytest", {"include-group": "other"}]},
}
THIRD_PARTY = """
| component | license |
|---|---|
| Django | BSD-3-Clause |
| psycopg + psycopg-binary | LGPL-3.0-only |
| pytest | MIT |

## Reviewed license exceptions

| package | license | reason |
|---|---|---|
| odd-pkg | Custom | reviewed 2026-10-21 |
"""


def test_direct_dependencies_and_listing() -> None:
    assert cl.direct_dependencies(PYPROJECT) == {"django", "psycopg", "new-pkg", "pytest"}
    errors = cl.check(PYPROJECT, THIRD_PARTY, [])
    assert errors == ["direct dependency 'new-pkg' is not in THIRD_PARTY.md"]


def test_license_allowlist_and_exceptions() -> None:
    assert cl.license_ok("MIT") and cl.license_ok("MIT OR Apache-2.0")
    assert cl.license_ok("(MIT AND BSD-3-Clause)")
    assert not cl.license_ok("GPL-3.0-only") and not cl.license_ok("")
    assert not cl.license_ok("MIT AND GPL-2.0-only")
    errors = cl.check(
        {"project": {"dependencies": []}},
        THIRD_PARTY,
        [
            ("bad-pkg", ["GPL-3.0-only"]),
            ("odd-pkg", ["Custom"]),
            ("good_pkg", ["BSD License", "x"]),
        ],
    )
    assert errors == ["license of 'bad-pkg' not on allowlist: ['GPL-3.0-only']"]
