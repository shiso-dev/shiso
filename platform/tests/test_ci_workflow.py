"""MR2 (REL-1, REL-2, REL-6, REL-7), audit F06: the CI workflow keeps its release rules. The
release runs on version tags only, in three jobs: build (no secret, read-only), sign (the protected
environment and the only secret) and publish (write access, attestation). It checks the tag against
pyproject.toml and publishes a GitHub Release with a build attestation. CI never runs on every
push."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
TRIGGERS = WORKFLOW[True]  # YAML 1.1 reads the key `on` as the boolean True
BUILD = WORKFLOW["jobs"]["release-build"]
SIGN = WORKFLOW["jobs"]["release-sign"]
PUBLISH = WORKFLOW["jobs"]["release-publish"]


def _text(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) + str(step.get("uses", "")) for step in job["steps"])


RELEASE_TEXT = _text(BUILD) + _text(PUBLISH)


def test_ci_runs_on_development_main_ci_branches_pull_requests_and_tags_only():
    assert TRIGGERS["push"]["branches"] == ["development", "main", "ci/**", "!ci/quick/**"]
    assert TRIGGERS["push"]["tags"]
    assert "pull_request" in TRIGGERS


def test_no_path_filter_skips_ci():
    # tests read docs/protocol/vectors, docs/api/openapi.json and the test locks (REL-2)
    assert "paths-ignore" not in TRIGGERS["push"]
    assert "paths-ignore" not in (TRIGGERS["pull_request"] or {})


def test_ci_passed_waits_for_every_check():
    waits_not = {"ci-passed", "coverage"}  # coverage only reports a number
    checks = {name for name in WORKFLOW["jobs"] if not name.startswith("release-")} - waits_not
    assert set(WORKFLOW["jobs"]["ci-passed"]["needs"]) == checks


def test_release_runs_on_tags_after_every_check_in_a_protected_environment():
    assert "refs/tags/" in BUILD["if"]
    assert "refs/heads/main" not in BUILD["if"]
    assert BUILD["needs"] == ["ci-passed"]
    assert SIGN["needs"] == ["release-build"]
    assert SIGN["environment"] == "release"
    assert PUBLISH["needs"] == ["release-sign"]


def test_each_release_job_has_only_the_power_it_needs():
    assert BUILD["permissions"] == {"contents": "read"}
    assert SIGN["permissions"] == {}
    assert PUBLISH["permissions"] == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }
    assert WORKFLOW["permissions"] == {"contents": "read"}


def test_the_signing_secret_reaches_only_the_sign_job_which_runs_no_repository_code():
    text = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    assert text.count("secrets.SHISO_RELEASE_SIGNING_KEY") == 1
    assert "SHISO_RELEASE_SIGNING_KEY" not in _text(BUILD) + _text(PUBLISH)
    assert "openssl pkeyutl -sign" in _text(SIGN)
    assert not any("checkout" in str(s.get("uses", "")) for s in SIGN["steps"])
    for job in (BUILD, PUBLISH):
        checkout = next(s for s in job["steps"] if "checkout" in str(s.get("uses", "")))
        assert checkout["with"]["persist-credentials"] is False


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


def _step(job: str, *, name: str) -> dict[str, Any]:
    return next(s for s in WORKFLOW["jobs"][job]["steps"] if s.get("name") == name)


def test_browser_traces_are_uploaded_on_failure_only_and_kept_briefly():
    assert WORKFLOW["jobs"]["test"]["env"]["SHISO_TRACE_DIR"].endswith("/traces")
    step = _step("test", name="Upload browser traces")
    assert step["if"] == "failure()"
    assert step["uses"].startswith("actions/upload-artifact@")
    assert step["with"]["path"] == "traces/"
    assert step["with"]["retention-days"] <= 7
    assert "matrix.shard" in step["with"]["name"] and "run_attempt" in step["with"]["name"]


def test_every_shard_reports_and_uploads_its_junit_xml():
    assert "--junitxml=junit/shard-${{ matrix.shard }}.xml" in _text(WORKFLOW["jobs"]["test"])
    tally = _step("test", name="Failed tests in this shard")
    assert tally["if"] == "!cancelled()"
    assert 'scripts/flaky-tally.py junit >> "$GITHUB_STEP_SUMMARY"' in tally["run"]
    upload = _step("test", name="Upload JUnit XML")
    assert upload["if"] == "!cancelled()"
    assert upload["with"]["path"] == "junit/"
    assert "matrix.shard" in upload["with"]["name"] and "run_attempt" in upload["with"]["name"]


def test_dependencies_are_updated_weekly_and_scanned_in_ci():
    dependabot = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text())
    ecosystems = {u["package-ecosystem"] for u in dependabot["updates"]}
    assert {"uv", "npm", "gomod", "github-actions"} <= ecosystems
    assert all(u["schedule"]["interval"] == "weekly" for u in dependabot["updates"])
    text = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    for scanner in ("pip-audit", "npm audit", "govulncheck"):
        assert scanner in text


@pytest.mark.parametrize(
    ("job", "scanner"),
    [
        ("agent", "govulncheck"),
        ("web", "npm audit --audit-level=high"),
        ("licenses", "pip-audit@2.9.0"),
    ],
)
def test_every_scan_for_known_flaws_can_fail_the_job(job: str, scanner: str):
    scans = [s for s in WORKFLOW["jobs"][job]["steps"] if scanner in s.get("run", "")]
    assert len(scans) == 1
    assert "continue-on-error" not in scans[0]
    assert "report only" not in scans[0]["name"]


def test_updates_wait_seven_days_after_a_release():
    dependabot = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text())
    assert dependabot["updates"]
    for entry in dependabot["updates"]:
        assert entry.get("cooldown") == {"default-days": 7}, entry


def _runs(job: str) -> list[str]:
    return [str(step.get("run", "")).strip() for step in WORKFLOW["jobs"][job]["steps"]]


def test_the_formatting_of_python_and_go_is_checked():
    assert "uv run ruff format --check" in _runs("lint")
    assert 'test -z "$(gofmt -l . | tee /dev/stderr)"' in _runs("agent")


def test_staticcheck_reads_the_agent_with_and_without_its_acceptance_builds():
    tool = "go run honnef.co/go/tools/cmd/staticcheck@v0.8.2"
    assert f"{tool} ./..." in _runs("agent")
    assert f"{tool} -tags a7test ./..." in _runs("agent")


def test_the_agent_tests_print_their_coverage():
    assert "go test -race -cover ./..." in _runs("agent")


def test_the_lint_rules_have_their_own_test_in_the_web_job():
    assert '"eslint.config.test.js"' in (REPO / "web" / "vite.config.ts").read_text()


def test_every_shard_measures_coverage_and_one_job_reports_it_without_holding_ci_back():
    tests = next(s for s in WORKFLOW["jobs"]["test"]["steps"] if "--dist loadfile" in str(s))
    assert "--cov --cov-report=" in tests["run"]
    assert "matrix.shard" in tests["env"]["COVERAGE_FILE"]
    upload = _step("test", name="Upload coverage data")
    assert upload["with"]["include-hidden-files"] is True
    assert "matrix.shard" in upload["with"]["name"] and "run_attempt" in upload["with"]["name"]
    report = _text(WORKFLOW["jobs"]["coverage"])
    assert '"coverage@$COVERAGE_VERSION" combine' in report
    assert '"coverage@$COVERAGE_VERSION" report' in report
    assert "GITHUB_STEP_SUMMARY" in report
    assert "coverage" not in WORKFLOW["jobs"]["ci-passed"]["needs"]
    # what writes the data is the version that reads it
    assert '"coverage==$COVERAGE_VERSION"' in _text(WORKFLOW["jobs"]["test"])


def test_every_place_names_the_same_go_version():
    text = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    in_ci = re.findall(r'(?:go-version|GO_VERSION): "([^"]+)"', text)
    dockerfile = (REPO / ".devcontainer" / "Dockerfile").read_text()
    in_image = re.findall(r"^ARG GO_VERSION=(.+)$", dockerfile, re.MULTILINE)
    third_party = (REPO / "THIRD_PARTY.md").read_text(encoding="utf-8")
    in_table = re.findall(r"^\| Go \| ([^ ]+) \|", third_party, re.MULTILINE)
    assert in_ci and in_image and in_table
    assert len({*in_ci, *in_image, *in_table}) == 1


def test_a_run_with_its_own_settings_is_not_cut_into_shards():
    """With SHISO_SHARD it would drop the files of the other shards without a word."""
    own = [s for s in WORKFLOW["jobs"]["test"]["steps"] if "--ds=" in str(s.get("run", ""))]
    assert own
    assert [s["run"] for s in own if (s.get("env") or {}).get("SHISO_SHARD") != ""] == []
