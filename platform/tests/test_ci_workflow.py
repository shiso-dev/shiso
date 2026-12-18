"""MR2 (REL-1, REL-2, REL-6, REL-7): the CI workflow keeps its release rules. The release job runs
on version tags only, from a protected environment, checks the tag against pyproject.toml, and
publishes a GitHub Release with a build attestation. CI never runs on every push."""

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
TRIGGERS = WORKFLOW[True]  # YAML 1.1 reads the key `on` as the boolean True
RELEASE = WORKFLOW["jobs"]["release"]
RELEASE_TEXT = "\n".join(
    str(step.get("run", "")) + str(step.get("uses", "")) for step in RELEASE["steps"]
)


def test_ci_runs_on_development_main_ci_branches_pull_requests_and_tags_only():
    assert TRIGGERS["push"]["branches"] == ["development", "main", "ci/**"]
    assert TRIGGERS["push"]["tags"]
    assert "pull_request" in TRIGGERS


def test_no_path_filter_skips_ci():
    # tests read docs/protocol/vectors, docs/api/openapi.json and the test locks (REL-2)
    assert "paths-ignore" not in TRIGGERS["push"]
    assert "paths-ignore" not in (TRIGGERS["pull_request"] or {})


def test_release_runs_on_tags_after_every_check_in_a_protected_environment():
    assert "refs/tags/" in RELEASE["if"]
    assert "refs/heads/main" not in RELEASE["if"]
    assert RELEASE["needs"] == ["ci-passed"]
    assert RELEASE["environment"] == "release"


def test_release_permissions_are_the_three_it_needs():
    assert RELEASE["permissions"] == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }
    assert WORKFLOW["permissions"] == {"contents": "read"}


def test_release_uses_the_tag_as_the_version_and_checks_it_against_pyproject():
    assert "0.1.0-ci" not in RELEASE_TEXT
    assert "GITHUB_REF_NAME" in RELEASE_TEXT
    assert "pyproject.toml" in RELEASE_TEXT


def test_release_attests_and_publishes_a_github_release():
    assert "actions/attest@" in RELEASE_TEXT
    assert "gh release create" in RELEASE_TEXT


def test_every_action_is_pinned_to_a_commit():
    for job in WORKFLOW["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert len(step["uses"].split("@")[1]) == 40, step["uses"]


def test_dependencies_are_updated_weekly_and_scanned_in_ci():
    dependabot = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text())
    ecosystems = {u["package-ecosystem"] for u in dependabot["updates"]}
    assert {"uv", "npm", "gomod", "github-actions"} <= ecosystems
    assert all(u["schedule"]["interval"] == "weekly" for u in dependabot["updates"])
    text = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    for scanner in ("pip-audit", "npm audit", "govulncheck"):
        assert scanner in text
