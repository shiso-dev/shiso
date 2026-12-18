"""The locked-tests check fails when it finds no lock files (decision 0182 point 5, REL-4)."""

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "check_locked_tests", Path(__file__).resolve().parents[2] / "scripts/check_locked_tests.py"
)
assert SPEC and SPEC.loader
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


def test_no_lock_files_fails_with_a_message(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.main([]) == 1
    assert "no lock files" in capsys.readouterr().out.lower()
