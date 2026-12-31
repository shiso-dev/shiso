"""scripts/release/prepare.py and notes.py: one command writes the version everywhere, and the notes
come from CHANGELOG.md. The scripts run only on a copy of the tree in a temporary folder."""

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TREE = (".gitignore", "docs", "platform", "pyproject.toml", "scripts", "uv.lock", "web")
SKIP = shutil.ignore_patterns(".env*", "node_modules", ".venv", "dist", "__pycache__", ".*_cache")
FIRST = "1.0.0-alpha.1"
CHANGELOG = f"""# Changelog

## [Unreleased]

## [{FIRST}]

### Before you upgrade

- Stop the old worker first.

### Added

- Servers can be read.

### Security

- A link can be used only once.
"""
FINGERPRINT = "ab" * 32
IMAGE = "ghcr.io/example/shiso@sha256:" + "cd" * 32


def run(root: Path, *command: str, path: str = "") -> subprocess.CompletedProcess[str]:
    """Run in the copy, without what this test run itself put into the environment."""
    own = ("PYTEST_", "GIT_", "SHISO_SHARD", "SHISO_TRACE_DIR", "SHISO_TEST_MAP", "DJANGO_SETTINGS")
    env = {k: v for k, v in os.environ.items() if not k.startswith(own)}
    env["PATH"] = path + env["PATH"]
    return subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)


def git(root: Path, *arguments: str) -> str:
    who = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    done = run(root, "git", *who, *arguments)
    assert done.returncode == 0, done.stderr
    return done.stdout


def prepare(root: Path, version: str, path: str = "") -> subprocess.CompletedProcess[str]:
    return run(root, sys.executable, "scripts/release/prepare.py", version, path=path)


def commit_changelog(root: Path, text: str) -> None:
    (root / "CHANGELOG.md").write_text(text)
    git(root, "commit", "-qam", "changelog")


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("release") / "tree"
    for name in TREE:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / name).is_dir():
            shutil.copytree(ROOT / name, root / name, ignore=SKIP)
        else:
            shutil.copy(ROOT / name, root / name)
    (root / "CHANGELOG.md").write_text(CHANGELOG)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "tree")
    return root


@pytest.fixture
def tree(source: Path, tmp_path: Path) -> Path:
    git(source, "clone", "-q", str(source), str(tmp_path / "tree"))
    return tmp_path / "tree"


@pytest.fixture(scope="module")
def prepared(source: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("prepared") / "tree"
    git(source, "clone", "-q", str(source), str(root))
    done = prepare(root, FIRST)
    assert done.returncode == 0, done.stderr
    return root


def refused(root: Path, version: str, reason: str) -> None:
    before = git(root, "status", "--porcelain")
    done = prepare(root, version)
    assert done.returncode != 0
    assert re.search(reason, done.stderr), done.stderr
    assert git(root, "status", "--porcelain") == before


# --- one version everywhere ---------------------------------------------------------------------


def versions(root: Path) -> set[str]:
    package = json.loads((root / "web/package.json").read_text())
    lock = json.loads((root / "web/package-lock.json").read_text())
    api = json.loads((root / "docs/api/openapi.json").read_text())
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    found = [project["version"], package["version"], lock["version"], api["info"]["version"]]
    return {*found, lock["packages"][""]["version"]}


def locked_version(root: Path) -> str:
    packages = tomllib.loads((root / "uv.lock").read_text())["package"]
    return str(next(p["version"] for p in packages if p["name"] == "shiso"))


def test_every_file_says_the_version_as_the_tag_does(prepared: Path) -> None:
    assert versions(prepared) == {FIRST}
    assert locked_version(prepared) == "1.0.0a1"  # uv's own spelling


def test_only_the_files_with_a_version_change(prepared: Path) -> None:
    changed = set(git(prepared, "diff", "--name-only").split())
    manifests = {
        p.relative_to(prepared).as_posix() for p in prepared.glob("platform/*/__manifest__.py")
    }
    assert changed == manifests | {
        "CHANGELOG.md", "docs/api/openapi.json", "docs/modules/template/__manifest__.py",
        "docs/modules/write-your-first-module.md",
        "platform/tests/addons/signin_example/__manifest__.py",
        "platform/tests/sample_extension/__manifest__.py", "pyproject.toml", "uv.lock",
        "web/package.json", "web/package-lock.json",
    }  # fmt: skip


def test_the_lock_file_fits_the_project_file(prepared: Path) -> None:
    done = run(prepared, "uv", "lock", "--check")  # what `uv sync --locked` asks first
    assert done.returncode == 0, done.stderr


def test_the_api_file_is_what_shiso_generates(prepared: Path) -> None:
    done = run(prepared, sys.executable, "scripts/check_openapi.py")
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_modules_load_and_their_tests_pass(prepared: Path) -> None:
    names = ("modules", "module_imports", "module_layout", "permission_keys_layering")
    files = [f"platform/tests/test_{name}.py" for name in names]
    done = run(prepared, sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *files)
    assert done.returncode == 0, done.stdout[-3000:]


def test_nothing_still_names_the_old_series(prepared: Path) -> None:
    has_its_own = {
        "platform/tests/test_controllers.py",  # its own series and its own folder of modules
        "platform/shiso/modules.py",  # the text of an error
        "platform/base/tests/test_modules_change.py",  # made-up rows, no module behind them
        "platform/tests/test_modules_screen_e2e.py",
        "platform/tests/test_prepare_release.py",
    }
    left = {
        p.relative_to(prepared).as_posix()
        for folder in ("platform", "docs")
        for p in (prepared / folder).rglob("*")
        # not the end of 20.0.1.0, a version of an Odoo module
        if p.suffix in (".py", ".md")
        and re.search(r"(?<!\d)0\.0\.1\.", p.read_text(encoding="utf-8"))
    }
    assert left - has_its_own == set()


def test_the_changelog_section_gets_the_date(prepared: Path) -> None:
    text = (prepared / "CHANGELOG.md").read_text()
    assert re.search(rf"^## \[{re.escape(FIRST)}\] - \d{{4}}-\d\d-\d\d$", text, re.M)
    assert abs((datetime.now(UTC).date() - section_date(text)).days) <= 1
    assert "## [Unreleased]\n" in text


def section_date(text: str) -> date:
    found = re.search(r"\] - (\S+)$", text, re.M)
    assert found
    return datetime.strptime(found[1], "%Y-%m-%d").date()


def test_later_releases_in_the_same_and_in_a_new_series(tree: Path) -> None:
    for version, series in ((FIRST, "1.0"), ("1.0.0-beta.1", "1.0"), ("1.1.0", "1.1")):
        commit_changelog(tree, f"{CHANGELOG}\n## [{version}x]\n".replace(FIRST, version))
        done = prepare(tree, version)
        assert done.returncode == 0, done.stderr
        assert versions(tree) == {version}
        page = (tree / "docs/modules/write-your-first-module.md").read_text(encoding="utf-8")
        assert f"(`{series}` today)" in page
        assert page.count(f"{series}.1.0.0") == 2
        assert (
            f'"version": "{series}.1.0.0"' in (tree / "platform/base/__manifest__.py").read_text()
        )
        git(tree, "commit", "-qam", version)
        git(tree, "tag", version)


# --- what is refused, with nothing changed --------------------------------------------------------


@pytest.mark.parametrize(
    "version",
    ["v1.0.0", "01.0.0", "1.0.0-alpha.01", "1.0", "1.0.0-1", "1.0.0-gamma.1", "1.0.0a1", "1.0.0\n"],
)
def test_a_version_in_another_form_is_refused(tree: Path, version: str) -> None:
    refused(tree, version, "is not a version")


@pytest.mark.parametrize("version", ["1.0.0-alpha.2", "1.0.0-alpha.10", "1.0.0-alpha.9", "0.9.0"])
def test_a_version_that_is_not_newer_than_the_last_tag_is_refused(tree: Path, version: str) -> None:
    for tag in ("1.0.0-alpha.9", "1.0.0-alpha.10", "something-else"):
        git(tree, "tag", tag)
    commit_changelog(tree, CHANGELOG.replace(FIRST, version))
    refused(tree, version, r"not newer than the last tag, 1\.0\.0-alpha\.10")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("# Changelog\n\n## [Unreleased]\n\n- A line.\n", "exactly one section"),
        (CHANGELOG + CHANGELOG, "exactly one section"),
        (f"## [{FIRST}]\n\n### Added\n\n<!-- later -->\n\n## [0.9.0]\n\n- Old.\n", "is empty"),
        (f"## [{FIRST}]\n\n### Secruity\n\n- A fix.\n", "Secruity"),
        (f"## [{FIRST}]\n\n### Fixed\n\n- One.\n\n### Fixed\n\n- Two.\n", "Fixed"),
        (f"## [{FIRST}]\n\n- Found by @octocat.\n", "@octocat"),
    ],
)
def test_a_missing_empty_or_wrong_section_is_refused(tree: Path, text: str, reason: str) -> None:
    commit_changelog(tree, text)
    refused(tree, FIRST, reason)


def test_uncommitted_changes_are_refused_but_untracked_files_are_not_looked_at(tree: Path) -> None:
    (tree / "node_modules").write_text("")
    (tree / "uv.lock").write_text("changed")
    refused(tree, FIRST, "uncommitted")
    git(tree, "checkout", "-q", "uv.lock")
    assert prepare(tree, FIRST).returncode == 0


def test_a_module_of_another_series_is_refused(tree: Path) -> None:
    manifest = tree / "platform/mail/__manifest__.py"
    manifest.write_text(manifest.read_text().replace('"0.0.1.0.0"', '"0.3.1.0.0"'))
    git(tree, "commit", "-qam", "another series")
    refused(tree, FIRST, "platform/mail/__manifest__.py")


def test_when_the_lock_file_cannot_be_made_nothing_is_changed(tree: Path, tmp_path: Path) -> None:
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text("#!/bin/sh\necho half > uv.lock\necho ran > $0.ran\nexit 3\n")
    uv.chmod(0o755)
    done = prepare(tree, FIRST, path=f"{uv.parent}{os.pathsep}")
    assert done.returncode != 0
    assert uv.with_name("uv.ran").exists()
    assert git(tree, "status", "--porcelain") == ""


# --- the notes ---------------------------------------------------------------------------------


def notes(
    root: Path, *extra: str, fingerprint: str = FINGERPRINT
) -> subprocess.CompletedProcess[str]:
    command = (sys.executable, "scripts/release/notes.py", FIRST, "--fingerprint", fingerprint)
    return run(root, *command, *extra)


def test_the_notes_hold_every_part_in_order(prepared: Path, tmp_path: Path) -> None:
    table = tmp_path / "load.md"
    table.write_text("| Servers | Seconds |\n|---|---|\n| 100 | 2 |\n")
    other = IMAGE.replace("cd", "ef")
    done = notes(prepared, "--image", IMAGE, "--image", other, "--load-table", str(table))
    assert done.returncode == 0, done.stderr
    parts = [
        "## Before you upgrade", "Stop the old worker first.", "### Added", "Servers can be read.",
        "### Security", "used only once", "| 100 | 2 |", "sha256sum release-key.pub", FINGERPRINT,
        "docker pull", IMAGE, other,
    ]  # fmt: skip
    at = [done.stdout.find(part) for part in parts]
    assert -1 not in at and at == sorted(at), dict(zip(parts, at, strict=True))
    assert done.stdout.count("Before you upgrade") == 1
    assert "Unreleased" not in done.stdout
    assert not re.search(r"(?<![\w.-])@\w", done.stdout)  # no account name


def test_without_steps_by_hand_the_notes_still_say_so(tree: Path) -> None:
    (tree / "CHANGELOG.md").write_text(f"## [{FIRST}] - 2027-03-08\n\nThe first one.\n")
    done = notes(tree, "--image", IMAGE)
    assert done.returncode == 0, done.stderr
    assert done.stdout.index("## Before you upgrade") < done.stdout.index("The first one.")
    assert "## Load" not in done.stdout


@pytest.mark.parametrize(
    ("extra", "fingerprint"),
    [
        ((), FINGERPRINT),
        (("--image", "ghcr.io/example/shiso:latest"), FINGERPRINT),
        (("--image", IMAGE), "not-a-hash"),
    ],
)
def test_notes_without_a_real_digest_or_fingerprint_are_refused(
    prepared: Path, extra: tuple[str, ...], fingerprint: str
) -> None:
    done = notes(prepared, *extra, fingerprint=fingerprint)
    assert done.returncode != 0 and done.stdout == ""


def test_the_changelog_starts_with_the_first_release() -> None:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = re.findall(r"^## \[(.+?)\]", text, re.M)
    assert headings[0] == "Unreleased"
    assert all(int(h.split(".")[0]) >= 1 for h in headings[1:])  # nothing from before 1.0.0-alpha.1
