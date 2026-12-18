"""What the public tree must hold and must not hold (decision 0156; MR15: REL-8, REL-17).

The release tree is every tracked file except the private paths of 0156 point 3. Real names live
outside the tree: point SHISO_PRIVATE_TERMS_FILE at a file with one forbidden term per line.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = (
    ".claude/",
    "CLAUDE.md",
    ".impeccable/",
    ".tmp/",
    "graphify-out/",
    "docs/evidence/",
    "docs/decisions/",
)
LOCAL_PATH = re.compile(
    r"[A-Za-z]:[\\/]+(?:Users|Development)\b|/Users/[\w.-]+|/home/(?!deploy\b)[\w.-]+"
)
EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,})")
# Domains that cannot belong to a person (RFC 2606 and test-only names).
ALLOWED_EMAIL = re.compile(r"(^|\.)(example\.(com|org|net)|test|invalid|internal|service|x\.io)$")
# TRADEMARKS.md and SECURITY.md carry the public contact on purpose (owner, 18 Dec).
ALLOWED_FILES = {"platform/tests/test_release_hygiene.py", "TRADEMARKS.md", "SECURITY.md"}


def tracked_files() -> list[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
            encoding="utf-8",
        ).stdout
        return out.splitlines()
    except (
        subprocess.CalledProcessError,
        FileNotFoundError,
    ):  # git fails in the dev container's worktrees
        skip = {
            ".git",
            "node_modules",
            ".venv",
            "dist",
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            ".mypy_cache",
        }
        return [
            p.relative_to(ROOT).as_posix()
            for p in ROOT.rglob("*")
            if p.is_file() and not skip & set(p.relative_to(ROOT).parts)
        ]


def release_files() -> list[str]:
    return [
        n
        for n in tracked_files()
        if not n.startswith(PRIVATE) and n not in ALLOWED_FILES and (ROOT / n).is_file()
    ]


def text_of(name: str) -> str:
    data = (ROOT / name).read_bytes()
    return "" if b"\0" in data else data.decode("utf-8", "replace")


def test_release_tree_has_no_personal_data():
    terms = []
    if os.environ.get("SHISO_PRIVATE_TERMS_FILE"):
        terms = [
            t.lower()
            for t in Path(os.environ["SHISO_PRIVATE_TERMS_FILE"]).read_text().split("\n")
            if t.strip()
        ]
    found = []
    for name in release_files():
        text = text_of(name)
        found += [f"{name}: local path {m.group()}" for m in LOCAL_PATH.finditer(text)]
        found += [
            f"{name}: email {m.group()}"
            for m in EMAIL.finditer(text)
            if not ALLOWED_EMAIL.search(m.group(1))
        ]
        found += [f"{name}: term {t!r}" for t in terms if t in text.lower()]
    assert not found, "\n".join(found[:50])


@pytest.mark.parametrize("name", ["SECURITY.md", "CONTRIBUTING.md"])
def test_policy_files_exist(name):
    assert (ROOT / name).is_file()


def test_security_policy_points_at_private_reporting():
    text = (ROOT / "SECURITY.md").read_text().lower()
    assert "private" in text and "vulnerabilit" in text
    assert "public issue" in text  # tells reporters not to file one


def test_contributing_names_the_checks_a_change_must_pass():
    text = (ROOT / "CONTRIBUTING.md").read_text()
    for needle in ("pytest", "ruff", "mypy", "sign-off"):
        assert needle in text


def test_code_owners_cover_the_test_folders():
    owners = (ROOT / ".github/CODEOWNERS").read_text()
    patterns = [
        ln.split()[0] for ln in owners.splitlines() if ln.strip() and not ln.startswith("#")
    ]
    assert any("tests" in p for p in patterns), patterns  # platform/**/tests
    assert any(p.startswith("/web/src") or p.startswith("web/src") for p in patterns), patterns


def test_readme_is_current():
    text = (ROOT / "README.md").read_text()
    assert not re.search(r"\bM0?1 to M0?4\b", text)
    assert "cron" not in text.lower()  # prunes are Temporal schedules; one way per concern (0162)


def test_readme_links_point_at_files_that_ship():
    text = (ROOT / "README.md").read_text()
    shipped = set(release_files())
    broken = []
    for target in re.findall(r"\]\((?!https?:|#|mailto:)([^)#\s]+)", text):
        path = (ROOT / target).resolve().relative_to(ROOT).as_posix()
        if not any(f == path or f.startswith(path.rstrip("/") + "/") for f in shipped):
            broken.append(target)
    assert not broken, broken
