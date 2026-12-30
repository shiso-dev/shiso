"""The restic that CI proves against locked storage is the one a release of the agent brings."""

import re
from pathlib import Path

from fleet.agents.management.commands import build_agent_dist as build

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"


def test_ci_proves_the_restic_that_a_release_brings() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    name, sha256 = build.TOOLS["restic-linux-amd64"]
    version = re.search(r'RESTIC_VERSION: "([^"]+)"', workflow)
    assert version and name == f"restic_{version[1]}_linux_amd64.bz2"
    assert f"RESTIC_SHA256: {sha256}\n" in workflow
