"""A module imports only itself and the modules it depends on (MOD1 part 2, decision 0159).

Every `.py` file of each module is read with `ast`, so imports inside functions, under
`TYPE_CHECKING` and in migrations count. `shiso` (the project package) is above every module.
There is no exception list.
"""

import ast
import tomllib
from pathlib import Path

import pytest
from django.conf import settings

from shiso.modules import Module, load_modules

PLATFORM = Path(__file__).resolve().parent.parent
SERIES = settings.SHISO_SERIES
PROJECT_PACKAGE = "shiso"
WHOLE_PLATFORM_TESTS = "tests"  # platform/tests, the whole-platform suite (MOD1 part 4b)


def reaches(modules: list[Module]) -> list[str]:
    """One message per import of a SHISO package that the importing module may not use."""
    by_name = {m.name: m for m in modules}

    def allowed(name: str) -> set[str]:
        out = {name}
        for dep in by_name[name].manifest["depends"]:
            out |= allowed(dep)
        return out

    problems = []
    for module in modules:
        ok = allowed(module.name)
        for file in sorted(module.path.rglob("*.py")):
            if "__pycache__" in file.parts:
                continue
            tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for dotted in names:
                    top = dotted.split(".")[0]
                    if top == WHOLE_PLATFORM_TESTS:
                        problems.append(
                            f"{file.relative_to(module.path.parent)}:{node.lineno} "
                            f"module {module.name} imports the whole-platform tests ({dotted})"
                        )
                    if (top in by_name or top == PROJECT_PACKAGE) and top not in ok:
                        problems.append(
                            f"{file.relative_to(module.path.parent)}:{node.lineno} "
                            f"module {module.name} reaches {top} ({dotted})"
                        )
    return problems


def test_no_module_reaches_a_module_it_does_not_depend_on() -> None:
    modules = load_modules(PLATFORM, [], SERIES)
    assert reaches(modules) == []


def test_loaded_add_ons_are_scanned_too() -> None:

    core = {m.name for m in load_modules(PLATFORM, [], SERIES)}
    assert core <= {m.name for m in settings.SHISO_MODULES}
    assert reaches(list(settings.SHISO_MODULES)) == []  # core and every loaded add-on


def test_a_module_may_import_what_its_dependencies_depend_on(tmp_path: Path) -> None:
    for name, depends in (("low", []), ("mid", ["low"]), ("top", ["mid"])):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "__init__.py").write_text("")
        (folder / "apps.py").write_text("")
        (folder / "__manifest__.py").write_text(
            repr(
                {
                    "name": name,
                    "version": f"{SERIES}.1.0.0",
                    "summary": name,
                    "author": "x",
                    "license": "LGPL-3.0-only",
                    "depends": depends,
                    "contract": 1,
                }
            )
        )
    (tmp_path / "top" / "ok.py").write_text("from low import x" + chr(10))
    assert reaches(load_modules(tmp_path, [], SERIES)) == []


def test_the_check_refuses_a_lower_module_importing_a_higher_one(tmp_path: Path) -> None:
    for name, depends in (("low", []), ("high", ["low"])):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "__init__.py").write_text("")
        (folder / "apps.py").write_text("")
        (folder / "__manifest__.py").write_text(
            repr(
                {
                    "name": name,
                    "version": f"{SERIES}.1.0.0",
                    "summary": name,
                    "author": "x",
                    "license": "LGPL-3.0-only",
                    "depends": depends,
                    "contract": 1,
                }
            )
        )
    (tmp_path / "low" / "screen.py").write_text("def f():\n    from high import thing\n")
    (tmp_path / "high" / "ok.py").write_text("from low import x\nimport shiso\n")
    found = reaches(load_modules(tmp_path, [], SERIES))
    assert sorted(found) == [
        "high/ok.py:2 module high reaches shiso (shiso)",
        "low/screen.py:2 module low reaches high (high)",
    ]


def test_a_module_file_may_not_import_the_whole_platform_tests(tmp_path: Path) -> None:
    folder = tmp_path / "low"
    folder.mkdir()
    (folder / "__init__.py").write_text("")
    (folder / "apps.py").write_text("")
    (folder / "__manifest__.py").write_text(
        repr(
            {
                "name": "low",
                "version": f"{SERIES}.1.0.0",
                "summary": "low",
                "author": "x",
                "license": "LGPL-3.0-only",
                "depends": [],
                "contract": 1,
            }
        )
    )
    (folder / "tests").mkdir()
    (folder / "tests" / "test_x.py").write_text("from tests.m02_world import ensure_roles\n")
    (folder / "tests" / "test_y.py").write_text("def f():\n    import tests.settings\n")
    (folder / "tests" / "test_ok.py").write_text("from .helpers import thing\n")
    found = reaches(load_modules(tmp_path, [], SERIES))
    assert sorted(found) == [
        "low/tests/test_x.py:1 module low imports the whole-platform tests (tests.m02_world)",
        "low/tests/test_y.py:2 module low imports the whole-platform tests (tests.settings)",
    ]


@pytest.mark.parametrize("name", ["base", "fleet", "discovery", "monitoring", "workflows"])
def test_every_core_module_keeps_its_tests_in_its_own_tests_folder(name: str) -> None:
    folder = PLATFORM / name / "tests"
    assert list(folder.glob("test_*.py")), f"{name}/tests holds no test files"


def test_pytest_collects_every_module_tests_folder() -> None:
    config = tomllib.loads((PLATFORM.parent / "pyproject.toml").read_text(encoding="utf-8"))
    testpaths = set(config["tool"]["pytest"]["ini_options"]["testpaths"])
    wanted = {"platform/tests"} | {
        f"platform/{m}/tests" for m in ("base", "fleet", "discovery", "monitoring", "workflows")
    }
    assert wanted <= testpaths
