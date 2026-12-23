"""Decisions 0171 and 0187 (security review M4): a setting moved into the store is no longer read
from the environment, so no instruction for deployers may still tell them to set it. A deployer who
set SHISO_MFA_REQUIRED_ROLES would believe developers need two-step sign-in while nothing reads it.
Decision records are history and may name the old variables; everything a deployer reads may not."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

IGNORED = [
    "SHISO_MFA_REQUIRED_ROLES", "SHISO_AUDIT_RETENTION_DAYS", "SHISO_OPERATION_RETENTION_DAYS",
    "SHISO_TASK_OUTPUT_RETENTION_DAYS", "SHISO_AGENT_STALE_SECONDS",
    "SHISO_AGENT_TASK_TTL_SECONDS", "SHISO_SAMPLE_INTERVAL_SECONDS",
]  # fmt: skip
SKIPPED_PARTS = {"node_modules", "dist", ".git", ".tmp", ".claude", "__pycache__", "decisions",
                 "evidence", "tests", "graphify-out", ".mypy_cache", ".venv"}  # fmt: skip


def reader_files() -> Iterator[Path]:
    """What a deployer or a module reader sees: env examples, READMEs, add-on description pages,
    the docs, and the scripts that set up an environment."""
    for path in ROOT.rglob("*"):
        relative = path.relative_to(ROOT).parts
        if not path.is_file() or set(relative) & SKIPPED_PARTS:
            continue
        name = path.name
        if (
            name.startswith(".env")
            or name.lower().startswith("readme")
            or path.parent.name == "description"
            or relative[0] in {"docs", "deploy", "scripts"}
        ):
            yield path


@pytest.mark.parametrize("name", IGNORED)
def test_no_doc_env_example_readme_description_or_script_mentions_an_ignored_variable(name):
    hits = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in reader_files()
        for number, line in enumerate(path.read_text("utf-8", errors="ignore").splitlines(), 1)
        if re.search(rf"\b{name}\b", line)
    ]
    assert hits == []


def test_the_scan_sees_the_files_it_is_meant_to_check():
    names = {p.name for p in reader_files()}
    assert ".env.example" in names and "README.md" in names and "index.html" in names
