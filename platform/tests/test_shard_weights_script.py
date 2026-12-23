"""scripts/shard-weights.py reads JUnit XML as well as --durations logs."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[2]


def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sw", REPO / "scripts" / "shard-weights.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def repo(tmp_path: Path) -> Path:
    for name in ("test_a.py", "test_b.py", "test_c.py"):
        path = tmp_path / "platform/tests" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return tmp_path


def junit(path: Path, classname: str, seconds: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'<testsuites><testsuite><testcase classname="{classname}" name="t" time="{seconds}"/>'
        "</testsuite></testsuites>"
    )


def test_junit_classnames_map_to_files_with_and_without_a_class(tmp_path: Path) -> None:
    root = repo(tmp_path)
    junit(root / "in/junit-1-1/shard-1.xml", "platform.tests.test_a", 2.0)
    junit(root / "in/junit-2-1/shard-2.xml", "platform.tests.test_b.TestThing", 3.0)
    # shard 1's extra --ds runs repeat files: not weights
    junit(root / "in/junit-1-1/extra-signin.xml", "platform.tests.test_a", 100.0)
    assert script().measure([root / "in"], root) == {
        "platform/tests/test_a.py": 2.0,
        "platform/tests/test_b.py": 3.0,
    }


def test_a_rerun_job_replaces_the_first_attempt(tmp_path: Path) -> None:
    root = repo(tmp_path)
    junit(root / "in/junit-1-2/shard-1.xml", "platform.tests.test_a", 4.0)
    junit(root / "in/junit-1-1/shard-1.xml", "platform.tests.test_a", 9.0)
    assert script().measure([root / "in"], root) == {"platform/tests/test_a.py": 4.0}


def test_a_durations_log_still_works(tmp_path: Path) -> None:
    root = repo(tmp_path)
    log = root / "run.log"
    log.write_text(
        "1.50s call     platform/tests/test_b.py::test_x\n"
        "0.50s setup    platform/tests/test_b.py::test_x\n"
    )
    assert script().measure([log], root) == {"platform/tests/test_b.py": 2.0}


def test_a_partial_run_keeps_other_weights_and_drops_deleted_files(tmp_path: Path) -> None:
    root = repo(tmp_path)
    old = {"platform/tests/test_a.py": 9.0, "platform/tests/test_gone.py": 4.0}
    merged, unweighted = script().merge(old, {"platform/tests/test_b.py": 2.0}, root)
    assert merged == {"platform/tests/test_a.py": 9.0, "platform/tests/test_b.py": 2.0}
    assert unweighted == ["platform/tests/test_c.py"]


def test_every_weight_names_a_test_file_that_exists() -> None:
    weights = json.loads((REPO / "platform/tests/shard_weights.json").read_text())
    assert [name for name in weights if not (REPO / name).is_file()] == []
