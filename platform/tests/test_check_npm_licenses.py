"""The npm gate checks optional packages, nested copies and scoped names too."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "check_npm_licenses", Path(__file__).resolve().parents[2] / "scripts/check_npm_licenses.py"
)
assert spec and spec.loader
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


@pytest.mark.parametrize(
    ("expression", "allowed"),
    [
        ("MIT", True),
        ("BSD-4-Clause", True),
        ("0BSD", True),
        ("(MIT OR GPL-3.0-only) AND ISC", True),
        ("GPL-3.0-only OR (MIT AND Apache-2.0)", True),
        ("MIT AND (ISC OR GPL-3.0-only)", True),
        ("MIT AND GPL-3.0-only", False),
        ("GPL-2.0-only", False),
        ("", False),
        ("MIT OR", False),
        ("(MIT", False),
        ("MIT)", False),
        ("MIT WITH made-up-exception", False),
        ("MIT || GPL-3.0-only", False),
    ],
)
def test_spdx_expressions(expression, allowed):
    assert gate.license_ok(expression) is allowed


def test_all_packages_and_only_reviewed_exceptions():
    lock = {
        "lockfileVersion": 3,
        "packages": {
            "": {"dependencies": {"@scope/dep": "1.0.0", "missing": "1.0.0"}},
            "node_modules/@scope/dep": {"license": "MIT"},
            "node_modules/dep/node_modules/bad": {"license": "GPL-3.0-only"},
            "node_modules/optional": {"license": "ISC", "optional": True},
            "node_modules/unknown": {},
            "node_modules/axe-core": {"license": "MPL-2.0"},
        },
    }
    third_party = """
| component | license |
| @scope/dep | MIT |
## Reviewed license exceptions
| package | license | reason |
| axe-core | MPL-2.0 | Reviewed for tests |
"""
    assert gate.check(lock, third_party) == [
        "direct npm dependency 'missing' is not in THIRD_PARTY.md",
        "license of 'bad' (node_modules/dep/node_modules/bad) not on allowlist: GPL-3.0-only",
        "license of 'unknown' (node_modules/unknown) not on allowlist: unknown",
    ]


def test_rejects_wrong_lockfile_format():
    assert gate.check({"lockfileVersion": 2}, "") == [
        "expected package-lock.json v3 with a root package"
    ]
