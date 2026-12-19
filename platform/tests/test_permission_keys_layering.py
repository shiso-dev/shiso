"""A module names a permission key, action type or task type only if it or a dependency declares it
(P6, audit rule R1, decisions 0159 and 0162).

Structural: Python, CSV and XML are read without a database. There is no exception list.
"""

import ast
import csv
from collections.abc import Iterator
from pathlib import Path

from lxml import etree

from shiso.modules import Module, load_modules

PLATFORM = Path(__file__).resolve().parent.parent
SERIES = "0.0"
PROJECT_PACKAGE = PLATFORM / "shiso"
SKIPPED_DIRS = {"__pycache__", "migrations", "tests"}


def _modules() -> list[Module]:
    return load_modules(PLATFORM, [], SERIES)


def _closure(module: Module, by_name: dict[str, Module]) -> set[str]:
    out = {module.name}
    for dep in module.manifest["depends"]:
        out |= _closure(by_name[dep], by_name)
    return out


def _declared_keys(module: Module) -> set[str]:
    keys: set[str] = set()
    for file in module.path.rglob("security/*_permissions.xml"):
        for rec in etree.parse(str(file)).iter("record"):
            if rec.get("model") == "shiso.permission":
                keys.add(rec.find("field[@name='key']").text.strip())
    return keys


def _python_files(root: Path) -> Iterator[Path]:
    for file in sorted(root.rglob("*.py")):
        if not SKIPPED_DIRS & set(file.relative_to(root).parts):
            yield file


def _literals(file: Path) -> Iterator[tuple[int, str]]:
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value


def _declarer_of_keys(modules: list[Module]) -> dict[str, str]:
    return {key: m.name for m in modules for key in _declared_keys(m)}


def _group_keys(value: str) -> list[str]:
    """`discover_hosts:all` -> `discover_hosts`; blank and `administrator` name no key."""
    return [v.split(":")[0].strip() for v in value.split(",") if v.strip()]


def _data_refs(module: Module) -> Iterator[tuple[str, str]]:
    """(where, key) for the CSV `permission` column and every XML `groups`."""
    for file in module.path.rglob("ir.model.access.csv"):
        for n, row in enumerate(csv.DictReader(file.open(encoding="utf-8")), 2):
            for key in _group_keys(row.get("permission", "")):
                yield f"{file.relative_to(PLATFORM)}:{n}", key
    for file in module.path.rglob("*.xml"):
        for el in etree.parse(str(file)).iter():
            if not isinstance(el.tag, str):
                continue
            value = el.get("groups") or (el.text if el.get("name") == "groups" else None)
            for key in _group_keys(value or ""):
                yield f"{file.relative_to(PLATFORM)}:{el.sourceline}", key


def test_every_permission_key_a_module_names_is_declared_in_its_closure() -> None:
    modules = _modules()
    by_name = {m.name: m for m in modules}
    declarer = _declarer_of_keys(modules)
    problems = []
    for module in modules:
        ok = _closure(module, by_name)
        for file in _python_files(module.path):
            for line, text in _literals(file):
                if text in declarer and declarer[text] not in ok:
                    problems.append(f"{file.relative_to(PLATFORM)}:{line} {module.name} names "
                                    f"{text!r}, declared by {declarer[text]}")  # fmt: skip
        for where, key in _data_refs(module):
            if key in declarer and declarer[key] not in ok:
                problems.append(f"{where} {module.name} names {key!r}, declared by {declarer[key]}")
    assert problems == []


def test_a_declared_key_is_written_only_in_its_modules_permission_keys_file() -> None:
    """One constant per key; the 7 bare `"discover_hosts"` sites and the project package too."""
    modules = _modules()
    declarer = _declarer_of_keys(modules)
    roots = [(m.path, m.name) for m in modules] + [(PROJECT_PACKAGE, "shiso")]
    problems = []
    for root, name in roots:
        for file in _python_files(root):
            if file.name == "permission_keys.py":
                continue
            for line, text in _literals(file):
                if text in declarer:
                    where = f"{file.relative_to(PLATFORM)}:{line}"
                    problems.append(
                        f"{where} {name} writes {text!r}: use {declarer[text]}.permission_keys"
                    )
    assert problems == []


def test_every_module_that_declares_keys_has_a_matching_permission_keys_file() -> None:
    """`permission_keys.py` holds keys the module declares, and `ready()` requires them all."""
    problems = []
    for module in _modules():
        declared = _declared_keys(module)
        if not declared:
            continue
        keys_file = next(iter(module.path.rglob("permission_keys.py")), None)
        if keys_file is None:
            problems.append(
                f"{module.name} declares {sorted(declared)} but has no permission_keys.py"
            )
            continue
        tree = ast.parse(keys_file.read_text(encoding="utf-8"))
        constants = {
            n.value.value
            for n in tree.body
            if isinstance(n, ast.Assign)
            and isinstance(n.value, ast.Constant)
            and isinstance(n.value.value, str)
            and n.targets[0].id.isupper()  # type: ignore[attr-defined]
        }
        if not constants <= declared:
            problems.append(
                f"{module.name}: permission_keys names undeclared {sorted(constants - declared)}"
            )
        apps = "".join(f.read_text(encoding="utf-8") for f in module.path.rglob("apps.py"))
        if "permission_files.require" not in apps or "permission_keys" not in apps:
            problems.append(f"{module.name}: ready() does not require permission_keys")
    assert problems == []


def test_fleet_does_not_name_discovery_action_or_task_types() -> None:
    """`host.discover` and the `discover.*` task types belong to discovery."""
    fleet = next(m for m in _modules() if m.name == "fleet")
    problems = [
        f"{file.relative_to(PLATFORM)}:{line} fleet names {text!r}"
        for file in _python_files(fleet.path)
        for line, text in _literals(file)
        if text == "host.discover" or text.startswith("discover.")
    ]
    assert problems == []
