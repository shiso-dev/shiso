"""CI proves the restic that SHISO names: it gets it with SHISO's own download, which holds the
one pin, and a release's signed list is made from the same archives."""

from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"


def job(name: str) -> str:
    text = WORKFLOW.read_text(encoding="utf-8")
    return text.split(f"\n  {name}:\n", 1)[1].split("\n  release-sign:\n")[0]


def test_ci_proves_the_restic_that_shiso_downloads() -> None:
    assert "manage.py get_programs --archives" in job("storage")
    assert "RESTIC_VERSION" not in WORKFLOW.read_text(encoding="utf-8")


def test_a_release_names_restic() -> None:
    build = job("release-build")
    assert "manage.py get_programs --archives" in build
    assert build.count('--tools "$RUNNER_TEMP/tools"') == 2
