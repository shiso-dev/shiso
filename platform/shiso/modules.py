"""Module loader: reads every `__manifest__.py` and decides which Django apps are installed.

It lives in the project package, not in `base`, because settings run before any app is loaded.
A manifest is data: it is read with `ast.literal_eval` and never executed, so a broken or hostile
manifest cannot run code at startup. Every problem stops startup with a message naming the module.
"""

import ast
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from base.modules.files import unchanged

REQUIRED = ("name", "version", "summary", "author", "license", "depends", "contract")
OPTIONAL = ("apps",)
# Odoo's common manifest keys (decision 0160): accepted, ignored where SHISO has no use for them.
ODOO_KEYS = (
    "category",
    "website",
    "images",
    "installable",
    "application",
    "auto_install",
    "external_dependencies",
    "maintainer",
    "price",
    "currency",
    "live_test_url",
    "description",
    "sequence",
    "data",
    "demo",
    "assets",
)
VERSION = re.compile(r"\d+\.\d+\.\d+\.\d+\.\d+")


class ModuleError(ImproperlyConfigured):
    pass


@dataclass(frozen=True)
class Module:
    name: str
    path: Path
    manifest: dict[str, Any]
    apps: tuple[str, ...]  # dotted Django app paths, in the manifest's order


def _is_app_folder(folder: Path) -> bool:
    return (folder / "__init__.py").is_file() and (folder / "apps.py").is_file()


def _literal_manifest(name: str, text: str) -> dict[str, Any]:
    try:
        manifest = ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError) as exc:
        raise ModuleError(f"Module {name}: manifest is not a plain literal ({exc})") from exc
    if not isinstance(manifest, dict):
        raise ModuleError(f"Module {name}: manifest must hold one dict")
    # a dict literal keeps the last of two equal keys without a word, which once hid a whole list
    tree = ast.parse(text, mode="eval").body
    written = (
        [ast.literal_eval(k) for k in tree.keys if k is not None]
        if isinstance(tree, ast.Dict)
        else []
    )
    if twice := sorted({k for k in written if written.count(k) > 1}, key=str):
        raise ModuleError(
            f"Module {name}: manifest key(s) written twice: {', '.join(map(str, twice))}"
        )
    return manifest


def _check_keys(name: str, manifest: dict[str, Any]) -> None:
    unknown = sorted(set(manifest) - set(REQUIRED) - set(OPTIONAL) - set(ODOO_KEYS))
    if unknown:
        raise ModuleError(f"Module {name}: unknown manifest key(s) {', '.join(map(str, unknown))}")
    missing = [key for key in REQUIRED if key not in manifest]
    if missing:
        raise ModuleError(f"Module {name}: missing manifest key(s) {', '.join(missing)}")
    if manifest["name"] != name:
        raise ModuleError(
            f"Module {name}: manifest name {manifest['name']!r} must match its folder"
        )
    if manifest["contract"] != 1:
        raise ModuleError(f"Module {name}: unsupported manifest contract {manifest['contract']!r}")


def _check_version_and_depends(name: str, manifest: dict[str, Any], series: str) -> None:
    version = manifest["version"]
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ModuleError(f"Module {name}: version {version!r} must look like 0.0.1.0.0")
    if ".".join(version.split(".")[:2]) != series:
        raise ModuleError(f"Module {name}: version {version} is not in SHISO series {series}")
    depends = manifest["depends"]
    if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
        raise ModuleError(f"Module {name}: depends must be a list of module names")


def _check_data(name: str, folder: Path, manifest: dict[str, Any]) -> None:
    data = manifest.get("data", [])
    if not isinstance(data, list) or not all(isinstance(d, str) for d in data):
        raise ModuleError(f"Module {name}: data must be a list of file names")
    for entry in data:
        # a data file must be among the files the install is held to (`base.modules.files`)
        if Path(entry).is_absolute() or {"..", "__pycache__"} & {*Path(entry).parts}:
            raise ModuleError(f"Module {name}: data file {entry!r} must be inside its folder")
        if not (folder / entry).is_file():
            raise ModuleError(f"Module {name}: data file {entry!r} does not exist")


def _apps_of(name: str, folder: Path, manifest: dict[str, Any]) -> tuple[str, ...]:
    if "apps" not in manifest:
        if _is_app_folder(folder):
            return (name,)  # a one-app module is itself the app
        raise ModuleError(f"Module {name}: not a Django app folder and lists no apps")
    entries = manifest["apps"]
    if not isinstance(entries, list) or not all(isinstance(a, str) for a in entries):
        raise ModuleError(f"Module {name}: apps must be a list of folder names")
    for entry in entries:
        if not entry.isidentifier() or not _is_app_folder(folder / entry):
            raise ModuleError(f"Module {name}: apps entry {entry!r} is not a Django app folder")
    return tuple(f"{name}.{entry}" for entry in entries)


def _read(folder: Path, series: str) -> Module:
    name = folder.name
    manifest = _literal_manifest(name, (folder / "__manifest__.py").read_text(encoding="utf-8"))
    _check_keys(name, manifest)
    _check_version_and_depends(name, manifest, series)
    _check_data(name, folder, manifest)
    return Module(name, folder, manifest, _apps_of(name, folder, manifest))


def _order(found: dict[str, Module]) -> list[Module]:
    """Dependencies first; among ready modules, the order they were found in."""
    for module in found.values():
        for dep in module.manifest["depends"]:
            if dep not in found:
                raise ModuleError(f"Module {module.name}: depends on {dep}, which is not installed")
    ordered: list[Module] = []
    done: set[str] = set()
    pending = list(found.values())
    while pending:
        ready = next((m for m in pending if set(m.manifest["depends"]) <= done), None)
        if ready is None:
            names = ", ".join(m.name for m in pending)
            raise ModuleError(f"Dependency cycle among modules: {names}")
        pending.remove(ready)
        done.add(ready.name)
        ordered.append(ready)
    return ordered


def load_modules(core_dir: Path, addon_dirs: Sequence[Path], series: str) -> list[Module]:
    """Validate every module found and return them ordered by `depends`."""
    found: dict[str, Module] = {}
    for root in (core_dir, *addon_dirs):
        for manifest_file in sorted(root.glob("*/__manifest__.py")):
            module = _read(manifest_file.parent, series)
            if module.name in found:
                raise ModuleError(
                    f"Module {module.name} is found twice: "
                    f"{found[module.name].path} and {module.path}"
                )
            found[module.name] = module
    return _order(found)


def api_names(modules: Sequence[Module]) -> dict[str, str]:
    """The names modules give their choices in the OpenAPI file, for `ENUM_NAME_OVERRIDES`: the
    `ENUM_NAMES` of each `api_names.py`, a file that imports nothing at its top."""
    names: dict[str, str] = {}
    for module in modules:
        file = f"{module.name}.api_names"
        found = import_module(file).ENUM_NAMES if find_spec(file) is not None else {}
        if twice := sorted(names.keys() & found.keys()):
            raise ModuleError(f"Module {module.name}: OpenAPI name {twice[0]} is already taken")
        names |= found
    return names


def addon_dirs_from(value: str) -> list[Path]:
    """`SHISO_ADDONS_PATH`: folders separated by `os.pathsep`; empty means none."""
    return [Path(p) for p in value.split(os.pathsep) if p.strip()]


# `SHISO_LOAD_ADDONS`: which modules a process loads. The module rows in the database decide; the
# other values are for the apply step, for tests and for building an image.
#   installed (default): add-ons whose row says installed or waiting to be disabled or deleted
#   pending: also add-ons waiting to be installed (the apply step must migrate them)
#   all: every add-on found, whatever the database says (tests that load a fixture add-on)
#   none: only `base`, without asking the database (tests, building an image)
# A real installation refuses the last two (settings.py): they ignore what is installed.
LOAD_STATES = {
    "installed": ("installed", "to_uninstall"),
    "pending": ("installed", "to_uninstall", "to_install"),
}


def wanted_add_ons(
    database: dict[str, Any], mode: str, found: Sequence[Module] = ()
) -> set[str] | None:
    """The add-on names the database says to load; None means every add-on found. When the files
    of one that waits for its install are not those that were confirmed, none that waits is loaded,
    so no changed code runs; the apply step then says which.

    Settings run before the database is ready, so this reads with one plain connection:
    - no `modules_module` table yet (a fresh install, before `migrate`): no add-on, core only;
    - the database cannot be reached: refuse to start, saying so (a guess could load nothing
      and hide installed modules, or load modules that were removed).
    """
    if mode == "all":
        return None
    if mode not in LOAD_STATES:
        raise ModuleError(
            f"SHISO_LOAD_ADDONS must be installed, pending, all or none, not {mode!r}"
        )
    import psycopg

    try:
        with psycopg.connect(
            host=database["HOST"],
            port=database["PORT"],
            dbname=database["NAME"],
            user=database["USER"],
            password=database["PASSWORD"],
            connect_timeout=5,
        ) as connection:
            row = connection.execute("SELECT to_regclass('modules_module')").fetchone()
            if row is None or row[0] is None:
                return set()
            states = list(LOAD_STATES[mode])
            names = connection.execute(
                "SELECT name FROM modules_module WHERE state = ANY(%s)", [states]
            ).fetchall()
            waiting: dict[str, str] = {}
            if mode == "pending":
                query = "SELECT name, confirmed_files FROM modules_module WHERE state = %s"
                waiting = dict(connection.execute(query, ["to_install"]).fetchall())
    except psycopg.errors.UndefinedColumn as exc:
        raise ModuleError(
            f"The database {database['NAME']} is older than this SHISO. "
            "Run scripts/migrate.sh first, then try again"
        ) from exc
    except psycopg.Error as exc:
        raise ModuleError(
            "Cannot read which add-ons are installed, so SHISO will not start. "
            f"The database {database['NAME']} at {database['HOST']} said: {exc}"
        ) from exc
    paths = {m.name: m.path for m in found}
    held = all(n in paths and unchanged(paths[n], confirmed) for n, confirmed in waiting.items())
    return {name for (name,) in names if held or name not in waiting}


def base_only(found: list[Module]) -> list[Module]:
    """`SHISO_LOAD_ADDONS=none`: SHISO as it is before anything is installed."""
    return [m for m in found if m.name == "base"]


def select_loaded(found: list[Module], core_dir: Path, wanted: set[str] | None) -> list[Module]:
    """Core modules always; add-ons only when wanted. An add-on needing one that is not loaded
    stops startup, naming both."""
    if wanted is None:
        return found
    loaded = [m for m in found if m.path.parent == core_dir or m.name in wanted]
    names = {m.name for m in loaded}
    for module in loaded:
        if missing := [d for d in module.manifest["depends"] if d not in names]:
            raise ModuleError(
                f"Module {module.name} is installed but needs {', '.join(missing)}, "
                "which is not installed"
            )
    return loaded
