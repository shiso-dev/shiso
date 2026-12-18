"""scripts/pick-tests.py: a fake map and a fake changed-file list in, the picked set out."""

import importlib.util
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("pick_tests", ROOT / "scripts/pick-tests.py")
assert spec and spec.loader
pt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pt)

A = "platform/tests/test_a.py"
B = "platform/tests/test_b.py"
TMAP = {
    f"{A}::test_one": {"py": ["platform/accounts/session.py"], "web": ["web/src/lib/x.ts"]},
    f"{A}::test_two": {"py": ["platform/accounts/other.py"], "web": []},
    f"{B}::test_three": {"py": ["platform/accounts/other.py"], "web": ["web/src/lib/x.ts"]},
}


def pick(changed: list[str], **kw: Any) -> Any:
    return pt.pick(changed, TMAP, **kw)


def test_python_file_picks_the_tests_that_ran_it():
    ids, _ = pick(["platform/accounts/session.py"])
    assert ids == [f"{A}::test_one"]


def test_web_module_picks_the_tests_whose_browser_loaded_it():
    ids, _ = pick(["web/src/lib/x.ts"])
    assert ids == [f"{A}::test_one", B]


def test_every_test_of_a_file_collapses_to_the_file_path():
    ids, _ = pick(["platform/accounts/other.py", "platform/accounts/session.py"])
    assert ids == [A, B]


def test_changed_test_file_runs_in_full():
    ids, _ = pick([B])
    assert ids == [B]


def test_new_test_file_not_in_map_runs_in_full():
    new = "platform/tests/test_new.py"
    ids, _ = pick([new])
    assert ids == [new]


def test_helper_picks_every_test_file_importing_it_through_helpers():
    ids, _ = pick(
        ["platform/tests/ui_gates.py"],
        dependents={"platform/tests/ui_gates.py": {A, "platform/tests/test_c.py"}},
    )
    assert ids == [A, "platform/tests/test_c.py"]


def test_unseen_platform_file_falls_back_to_full():
    ids, reasons = pick(["platform/shiso/settings.py"])
    assert ids == "FULL"
    assert "settings.py" in reasons[0]


def test_unseen_web_src_file_falls_back_to_full():
    ids, _ = pick(["web/src/styles/global.css"])
    assert ids == "FULL"


def test_missing_or_stale_map_falls_back_to_full():
    assert pt.pick(["platform/accounts/session.py"], {})[0] == "FULL"
    assert pick(["platform/accounts/session.py"], stale="older than conftest.py")[0] == "FULL"


def test_docs_tmp_and_outside_files_pick_nothing():
    ids, _ = pick(["docs/a.md", ".tmp/x.json", "deploy/dev/compose.yaml", "README.md"])
    assert ids == []


def test_vitest_and_markdown_files_do_not_force_full():
    ids, _ = pick(["web/src/lib/x.test.ts", "platform/accounts/NOTES.md"])
    assert ids == []


def test_helper_import_graph(tmp_path):
    (tmp_path / "helper.py").write_text("X = 1\n")
    (tmp_path / "mid.py").write_text("from .helper import X\n")
    (tmp_path / "test_a.py").write_text("from . import mid\n")
    (tmp_path / "test_b.py").write_text("import os\n")
    (tmp_path / "test_c.py").write_text("from .helper import X\n")
    dep = pt.import_graph(tmp_path, prefix="t")
    assert dep["t/helper.py"] == {"t/test_a.py", "t/test_c.py"}


def test_helper_import_graph_reads_every_test_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(pt, "ROOT", tmp_path)
    for name in ("tests", "base/tests", "fleet/tests"):
        (tmp_path / "platform" / name).mkdir(parents=True)
    (tmp_path / "platform/base/tests/helper.py").write_text("X = 1\n")
    (tmp_path / "platform/fleet/tests/test_a.py").write_text("from base.tests.helper import X\n")
    (tmp_path / "platform/tests/test_b.py").write_text("from base.tests import helper\n")
    (tmp_path / "platform/base/tests/test_c.py").write_text("from .helper import X\n")
    dirs = [tmp_path / "platform" / n for n in ("tests", "base/tests", "fleet/tests")]
    dep = pt.import_graph(dirs)
    assert dep["platform/base/tests/helper.py"] == {
        "platform/fleet/tests/test_a.py",
        "platform/tests/test_b.py",
        "platform/base/tests/test_c.py",
    }


def test_changed_module_test_file_runs_in_full():
    f = "platform/fleet/tests/test_a.py"
    ids, _ = pt.pick([f], {})
    assert ids == [f]
