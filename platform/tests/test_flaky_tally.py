"""scripts/flaky-tally.py counts failures per test id across JUnit XML files."""

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "flaky-tally.py"


def case(name: str, body: str = "") -> str:
    return f'<testcase classname="platform.tests.test_a" name="{name}">{body}</testcase>'


def xml(path: Path, *cases: str) -> None:
    path.write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>")


def tally(*args: Path) -> str:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_failures_are_counted_per_test_across_files(tmp_path: Path) -> None:
    failed = '<failure message="boom"/>'
    # a call failure and a teardown error of one test in one run are one failure
    xml(
        tmp_path / "shard-1.xml",
        case("test_x", failed),
        case("test_x", '<error message="t"/>'),
        case("test_ok"),
    )
    (tmp_path / "run2").mkdir()
    xml(tmp_path / "run2" / "shard-1.xml", case("test_x", failed), case("test_y", failed))
    out = tally(tmp_path)
    assert "| `platform.tests.test_a::test_x` | 2 | 0 |" in out
    assert "| `platform.tests.test_a::test_y` | 1 | 0 |" in out
    assert "test_ok" not in out


def test_quarantined_failures_are_shown_apart(tmp_path: Path) -> None:
    xfail = '<skipped type="pytest.xfail" message="quarantine"/>'
    other = '<skipped type="pytest.xfail" message="known bug"/>'
    xml(tmp_path / "shard-1.xml", case("test_q", xfail), case("test_known", other))
    out = tally(tmp_path)
    assert "| `platform.tests.test_a::test_q` | 0 | 1 |" in out
    assert "test_known" not in out


def test_no_failure_a_broken_file_and_no_file_all_succeed(tmp_path: Path) -> None:
    xml(tmp_path / "shard-1.xml", case("test_ok"))
    assert "No test failed" in tally(tmp_path)
    (tmp_path / "shard-2.xml").write_text("<testsuites><testsu")
    assert "shard-2.xml" in tally(tmp_path)
    assert "No JUnit" in tally(tmp_path / "missing")
