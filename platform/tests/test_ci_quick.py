"""The short CI run (workflow_dispatch with `files`): it tests only the named files, and can never
be taken for the full run that landing needs."""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
TEXT = (REPO / ".github" / "workflows" / "ci.yml").read_text()
WORKFLOW = yaml.safe_load(TEXT)
TRIGGERS = WORKFLOW[True]
JOBS = WORKFLOW["jobs"]
NOT_QUICK = "github.event_name != 'workflow_dispatch'"
RUNS_IN_BOTH = {"plan", "test", "ci-passed"}


def _plan_script() -> Any:
    spec = importlib.util.spec_from_file_location("ci_plan", REPO / "scripts" / "ci-plan.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_short_run_leaves_no_check_named_ci_passed():
    # Branch protection counts a skipped job as passed, so the job runs, under another name.
    job = JOBS["ci-passed"]
    assert job["if"] == "always()"
    assert job["name"] == (
        "${{ github.event_name == 'workflow_dispatch' && 'quick-not-a-full-run' || 'ci-passed' }}"
    )
    full, quick = job["steps"]
    assert full["if"] == NOT_QUICK and "skipped" in full["run"]
    assert quick["if"] == "github.event_name == 'workflow_dispatch'"
    assert quick["env"] == {
        "PLAN": "${{ needs.plan.result }}",
        "TEST": "${{ needs.test.result }}",
    }


def test_only_the_test_job_runs_in_a_short_run():
    for name, job in JOBS.items():
        if name not in RUNS_IN_BOTH and not name.startswith("release-"):
            assert job.get("if") == NOT_QUICK, name
    extra = [s for s in JOBS["test"]["steps"] if "matrix.shard == 1" in str(s.get("if", ""))]
    assert len(extra) == 4
    assert all(s["if"] == f"matrix.shard == 1 && {NOT_QUICK}" for s in extra)
    assert "if" not in JOBS["plan"] and "if" not in JOBS["test"]


def test_the_shards_of_both_runs_come_from_the_plan():
    test = JOBS["test"]
    assert test["needs"] == ["plan"]
    assert test["strategy"]["matrix"]["shard"] == "${{ fromJSON(needs.plan.outputs.shards) }}"
    assert test["env"]["SHISO_SHARD"] == "${{ matrix.shard }}/${{ needs.plan.outputs.total }}"
    assert test["env"]["SHISO_QUICK_FILES"] == "${{ needs.plan.outputs.files }}"


def test_what_was_typed_never_reaches_a_shell_line():
    assert TRIGGERS["workflow_dispatch"]["inputs"]["files"]["required"] is True
    for job in JOBS.values():
        for step in job["steps"]:
            run = step.get("run", "")
            assert "inputs." not in run and "outputs.files" not in run, run
    step = next(s for s in JOBS["plan"]["steps"] if "ci-plan.py" in s.get("run", ""))
    assert step["env"] == {"SHISO_QUICK_INPUT": "${{ inputs.files }}"}
    run = next(s["run"] for s in JOBS["test"]["steps"] if "--dist loadfile --cov" in str(s))
    assert 'read -ra files <<<"$SHISO_QUICK_FILES"' in run
    assert '"${files[@]}"' in run


def test_a_short_run_cancels_no_full_run():
    concurrency = WORKFLOW["concurrency"]
    assert concurrency["group"] == (
        "ci-${{ github.event_name == 'workflow_dispatch' && 'quick-' || '' }}${{ github.ref }}"
    )
    assert concurrency["cancel-in-progress"] == (
        "${{ github.event_name == 'workflow_dispatch'"
        " || startsWith(github.ref, 'refs/heads/ci/') }}"
    )


def test_no_release_job_can_start_from_a_short_run():
    assert JOBS["release-build"]["if"].startswith("github.event_name == 'push' &&")
    assert JOBS["release-sign"]["needs"] == ["release-build"]
    assert JOBS["release-publish"]["needs"] == ["release-sign"]
    for name in ("release-sign", "release-publish"):
        assert "if" not in JOBS[name]  # an `if` with always() would run it after a skipped build
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert "permissions" not in JOBS["plan"]


def test_a_push_to_a_quick_branch_starts_no_full_run():
    branches = TRIGGERS["push"]["branches"]
    assert branches.index("!ci/quick/**") > branches.index("ci/**")


def _repo(tmp_path: Path, weights: dict[str, float]) -> Path:
    for name in weights:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("def test_x(): pass\n")
    (tmp_path / "platform" / "tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "platform" / "tests" / "shard_weights.json").write_text(json.dumps(weights))
    return tmp_path


A, B, C, D = (f"platform/base/tests/test_{x}.py" for x in "abcd")


@pytest.mark.parametrize(
    ("seconds", "machines"),
    [([1], 1), ([300, 300], 1), ([301, 300], 2), ([700, 700, 1], 3), ([900] * 4, 3), ([5000], 1)],
)
def test_the_machines_follow_the_recorded_times(tmp_path, seconds, machines):
    files = [A, B, C, D][: len(seconds)]
    root = _repo(tmp_path, dict(zip(files, seconds, strict=True)))
    plan = _plan_script().quick_plan(f" {'  '.join(files)}\n{files[0]} ", root)
    assert plan == {
        "shards": list(range(1, machines + 1)),
        "total": machines,
        "files": " ".join(files),
    }


@pytest.mark.parametrize(
    "bad",
    [
        "platform/base/tests/test_missing.py",
        "platform/base/tests/helpers.py",
        "platform/base/tests/test_a.py::test_x",
        "platform/base/tests/../tests/test_a.py",
        "./platform/base/tests/test_a.py",
        "platform/base/tests/test_*.py",
        "platform/base/tests",
        "--collect-only",
        "-k",
        "$(id)",
        "platform/base/tests/test_a.py;id",
        "test_outside.py",
    ],
)
def test_anything_but_an_existing_test_file_is_refused(tmp_path, bad):
    root = _repo(tmp_path, {A: 1})
    (root / "platform" / "base" / "tests" / "helpers.py").write_text("")
    (root / "test_outside.py").write_text("")
    with pytest.raises(SystemExit, match="^::error::Not a test file of this repository: "):
        _plan_script().quick_plan(f"{A} {bad}", root)


@pytest.mark.parametrize("typed", ["", "  \n "])
def test_no_file_named_is_refused(tmp_path, typed):
    with pytest.raises(SystemExit, match="^::error::No test file was named"):
        _plan_script().quick_plan(typed, _repo(tmp_path, {A: 1}))


@pytest.mark.parametrize("name", ["signin_addon", "template_addon", "base_alone"])
def test_a_file_that_skips_itself_under_the_normal_settings_is_refused(name):
    """It would pass with nothing tested."""
    with pytest.raises(SystemExit, match="runs only in the full run"):
        _plan_script().quick_plan(f"platform/base/tests/test_{name}.py", REPO)


def test_the_full_run_keeps_its_14_shards():
    assert _plan_script().full_plan() == {"shards": list(range(1, 15)), "total": 14, "files": ""}


@pytest.mark.parametrize("event", ["push", "pull_request", "workflow_dispatch"])
def test_the_script_writes_the_outputs_of_the_job(event, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("SHISO_QUICK_INPUT", "platform/tests/test_ci_quick.py")
    _plan_script().main()
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    quick = event == "workflow_dispatch"
    assert lines["files"] == ("platform/tests/test_ci_quick.py" if quick else "")
    assert lines["total"] == ("1" if quick else "14")
    assert json.loads(lines["shards"]) == list(range(1, int(lines["total"]) + 1))
