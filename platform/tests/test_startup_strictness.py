"""Start-up is strict and single-sourced (R14): a typo or drift fails at start-up or in a test."""

import ast
import json
import re
from pathlib import Path

import pytest

from shiso.modules import ModuleError
from tests.test_modules import load, make_module

PLATFORM = Path(__file__).resolve().parent.parent
CORE = sorted(p.parent for p in PLATFORM.glob("*/__manifest__.py"))


def production_files() -> list[Path]:
    skip = {"tests", "node_modules", "migrations", ".venv"}
    return [
        p
        for p in PLATFORM.rglob("*.py")
        if not skip & set(p.relative_to(PLATFORM).parts) and p.name != "conftest.py"
    ]


def _shiso_name(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith("SHISO_")
    )


def _is_environ(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
    )


def environ_reads(tree: ast.AST) -> list[int]:
    """Lines that read a SHISO_* name from os.environ or os.getenv."""
    lines = []
    for node in ast.walk(tree):
        call_get = (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.args
            and _shiso_name(node.args[0])
            and (
                (node.func.attr in {"get", "pop"} and _is_environ(node.func.value))
                or (
                    node.func.attr == "getenv"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                )
            )
        )
        subscript = (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Load)
            and _is_environ(node.value)
            and _shiso_name(node.slice)
        )
        membership = (
            isinstance(node, ast.Compare)
            and _shiso_name(node.left)
            and any(isinstance(op, ast.In) for op in node.ops)
            and any(_is_environ(c) for c in node.comparators)
        )
        if call_get or subscript or membership:
            lines.append(getattr(node, "lineno", 0))
    return lines


def test_a_deployment_value_is_read_only_in_settings() -> None:
    found = []
    for path in production_files():
        if path == PLATFORM / "shiso" / "settings.py":
            continue
        found += [
            f"{path.relative_to(PLATFORM)}:{n}"
            for n in environ_reads(ast.parse(path.read_text(encoding="utf-8")))
        ]
    assert not found, f"SHISO_* read from os.environ outside settings.py: {found}"


def test_true_false_words_are_parsed_in_one_helper() -> None:
    """No `x.lower() in {"1", "true", ...}` anywhere but inside `_env_bool`."""
    found = []
    for path in production_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        allowed = {
            id(n)
            for f in ast.walk(tree)
            if isinstance(f, ast.FunctionDef) and f.name == "_env_bool"
            for n in ast.walk(f)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Compare)
                and id(node) not in allowed
                and isinstance(node.left, ast.Call)
                and isinstance(node.left.func, ast.Attribute)
                and node.left.func.attr == "lower"
                and any(isinstance(c, ast.Set) for c in node.comparators)
            ):
                found.append(f"{path.relative_to(PLATFORM)}:{node.lineno}")
    assert not found, f"true/false words read outside _env_bool: {found}"


@pytest.mark.parametrize("word", ["1", "true", "yes", "on", "YES"])
def test_static_collected_accepts_every_true_word(run_python, word: str) -> None:
    """`SHISO_STATIC_COLLECTED=yes` once meant false, quietly."""
    proc = run_python(
        "from django.conf import settings as s; print(s.SHISO_STATIC_COLLECTED)",
        SHISO_STATIC_COLLECTED=word,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["True"]


def test_enum_names_point_to_their_source_not_to_a_repeated_list(run_python) -> None:
    proc = run_python(
        "import json; from django.conf import settings as s; "
        "print(json.dumps(s.SPECTACULAR_SETTINGS['ENUM_NAME_OVERRIDES']))"
    )
    assert proc.returncode == 0, proc.stderr
    overrides = json.loads(proc.stdout)
    literal = [
        name
        for name, value in overrides.items()
        if not name.startswith("PermissionLevel")  # generated from the permission files
        and not (isinstance(value, str) and re.fullmatch(r"[\w]+(\.[\w]+)+", value))
    ]
    assert not literal, f"ENUM_NAME_OVERRIDES holds a literal list, not a dotted path: {literal}"


# --- manifests --------------------------------------------------------------------------------


def test_an_unknown_manifest_key_stops_loading_and_names_module_and_key(tmp_path) -> None:
    make_module(tmp_path, "alpha", datas=["views/a.xml"])  # a typo of "data"
    with pytest.raises(ModuleError) as err:
        load(tmp_path)
    assert "alpha" in str(err.value) and "datas" in str(err.value)


def _rank(entry: str) -> int:
    parts = Path(entry).parts
    if "security" in parts:
        return 0
    if "data" in parts:
        return 1
    if "views" in parts:
        return 3 if Path(entry).name.endswith("_menus.xml") else 2
    if Path(entry).name.endswith("_menus.xml"):
        return 3
    raise AssertionError(f"{entry}: not under security/, data/ or views/")


@pytest.mark.parametrize("folder", CORE, ids=lambda p: p.name)
def test_manifest_data_is_in_odoo_order(folder: Path) -> None:
    """security, then data, then views, then menus."""
    manifest = ast.literal_eval((folder / "__manifest__.py").read_text(encoding="utf-8"))
    data = manifest.get("data", [])
    ranks = [_rank(e) for e in data]
    assert ranks == sorted(ranks), f"{folder.name}: data is not security < data < views < menus"


# --- layout -----------------------------------------------------------------------------------


def app_folders() -> list[Path]:
    return sorted(
        a.parent
        for m in CORE
        for a in m.rglob("apps.py")
        if "node_modules" not in a.parts and "tests" not in a.relative_to(PLATFORM).parts
    )


@pytest.mark.parametrize("app", app_folders(), ids=lambda p: str(p.relative_to(PLATFORM)))
def test_views_py_is_not_next_to_a_views_folder(app: Path) -> None:
    assert not ((app / "views.py").exists() and (app / "views").is_dir()), (
        f"{app.relative_to(PLATFORM)}: views.py beside the views/ folder"
    )


@pytest.mark.parametrize("app", app_folders(), ids=lambda p: str(p.relative_to(PLATFORM)))
def test_no_script_sits_in_an_app_root(app: Path) -> None:
    assert not list(app.glob("*.sh")), f"{app.relative_to(PLATFORM)}: a shell script in the root"
