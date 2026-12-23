"""A `quarantine` test still runs, and its failure does not fail the run."""

import os
import subprocess
import sys
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1]

CASES = """
import pytest

@pytest.fixture
def bad_setup():
    raise RuntimeError("setup")

@pytest.fixture
def bad_teardown():
    yield
    raise RuntimeError("teardown")

@pytest.mark.quarantine
def test_call():
    print("ran")
    assert False

@pytest.mark.quarantine
def test_setup(bad_setup):
    pass

@pytest.mark.quarantine
def test_teardown(bad_teardown):
    pass

@pytest.mark.quarantine
def test_passes():
    pass
"""


def run(tmp_path: Path, code: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "test_cases.py").write_text(code)
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = quarantine: q\n")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.quarantine", "-p", "no:django",
         "-p", "no:cacheprovider", "--strict-markers", "-rxX", str(tmp_path)],
        cwd=tmp_path,
        env=os.environ | {"PYTHONPATH": str(PLATFORM)},
        capture_output=True,
        text=True,
        timeout=60,
    )  # fmt: skip


def test_quarantined_failures_run_and_do_not_block(tmp_path: Path) -> None:
    result = run(tmp_path, CASES)
    assert result.returncode == 0, result.stdout
    assert "XFAIL test_cases.py::test_call - quarantine" in result.stdout
    assert "XPASS test_cases.py::test_passes - quarantine" in result.stdout
    assert "XFAIL test_cases.py::test_setup" in result.stdout
    assert "XFAIL test_cases.py::test_teardown" in result.stdout


def test_an_unmarked_failure_still_fails_the_run(tmp_path: Path) -> None:
    result = run(tmp_path, CASES + "\ndef test_unmarked():\n    assert False\n")
    assert result.returncode == 1, result.stdout
