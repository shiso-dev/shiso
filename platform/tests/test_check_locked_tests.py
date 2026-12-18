"""scripts/lock_tests.py and scripts/check_locked_tests.py (decision 0171 point 16)."""

import importlib.util
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lock = _load("lock_tests")
check = _load("check_locked_tests")

TEST = "platform/tests/test_x.py"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(lock, "ROOT", tmp_path)
    monkeypatch.setattr(check, "ROOT", tmp_path)
    (tmp_path / "platform/tests").mkdir(parents=True)
    (tmp_path / TEST).write_text("def test_a():\n    assert 1\n")
    return tmp_path


def _lock(repo: Path, *paths: str) -> Path:
    lockfile = repo / "docs/evidence/locks/p.lock"
    assert lock.main([str(lockfile), *paths]) == 0
    return lockfile


def test_untouched_lock_passes(repo: Path) -> None:
    assert check.main([str(_lock(repo, TEST))]) == 0


def test_no_locks_fails(repo: Path) -> None:  # decision 0182 point 5; the old test expected a pass
    assert check.main([]) == 1


def test_changed_file_fails(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lockfile = _lock(repo, TEST)
    (repo / TEST).write_text("def test_a():\n    pass\n")
    assert check.main([str(lockfile)]) == 1
    assert f"changed: {TEST}" in capsys.readouterr().out


def test_deleted_file_fails(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lockfile = _lock(repo, TEST)
    (repo / TEST).unlink()
    assert check.main([str(lockfile)]) == 1
    assert f"missing: {TEST}" in capsys.readouterr().out


def test_renamed_file_fails(repo: Path) -> None:
    lockfile = _lock(repo, TEST)
    (repo / TEST).rename(repo / "platform/tests/test_y.py")
    assert check.main([str(lockfile)]) == 1


def test_no_arguments_checks_the_lock_directory(repo: Path) -> None:
    _lock(repo, TEST)
    (repo / TEST).write_text("changed\n")
    assert check.main([]) == 1


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True
    )


@pytest.mark.parametrize(
    "line",
    [
        "@pytest.mark.skip",
        "@pytest.mark.xfail(reason='x')",
        "@pytest.mark.skipif(True, reason='x')",
        "it.skip('a', () => {})",
        "test.skip('a', () => {})",
        "it.only('a', () => {})",
    ],
)
def test_new_skip_fails_with_diff_base(
    repo: Path, line: str, capsys: pytest.CaptureFixture[str]
) -> None:
    lockfile = _lock(repo, TEST)  # a lock must exist, or the check fails for that reason alone
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    (repo / "platform/tests/test_z.py").write_text(f"{line}\n")
    (repo / "web/src").mkdir(parents=True)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "skip")
    assert check.main(["--diff-base", "HEAD~1", str(lockfile)]) == 1
    assert "new skip marker" in capsys.readouterr().out


def test_diff_base_without_new_skip_passes(repo: Path) -> None:
    other = "platform/tests/test_other.py"  # locked and untouched; no lock files at all now fails
    (repo / other).write_text("def test_b():\n    assert 1\n")
    lockfile = _lock(repo, other)
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    (repo / TEST).write_text("def test_a():\n    assert 2\n")
    _git(repo, "commit", "-qam", "edit")
    assert check.main(["--diff-base", "HEAD~1", str(lockfile)]) == 0
