"""Module manifests and the loader (MOD1 part 1).

Settings run before any app, so the loader reads manifests as plain literals and decides which
Django apps are installed and in what order. These tests use small module folders in tmp_path
for the refusals, and the real tree for order, old import paths and per-module docs.
"""

import importlib
import importlib.util
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

PLATFORM = Path(__file__).resolve().parent.parent
SERIES = settings.SHISO_SERIES


def _modules() -> Any:
    return importlib.import_module("shiso.modules")


def make_module(root: Path, name: str, apps: list[str] | None = None, **manifest_overrides: object):
    """Write one module folder: a valid manifest, plus a Django app folder per entry."""
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, object] = {
        "name": name,
        "version": f"{SERIES}.1.0.0",
        "summary": f"{name} for tests",
        "author": "The SHISO Authors",
        "license": "LGPL-3.0-only",
        "depends": [],
        "contract": 1,
    }
    if apps is not None:
        manifest["apps"] = apps
    manifest.update(manifest_overrides)
    for key in [k for k, v in manifest.items() if v is _MISSING]:
        del manifest[key]
    (folder / "__manifest__.py").write_text(repr(manifest))
    for app_dir in [folder] if apps is None else [folder / a for a in apps]:
        app_dir.mkdir(exist_ok=True)
        (app_dir / "__init__.py").write_text("")
        (app_dir / "apps.py").write_text("")
    return folder


_MISSING = object()


def load(core: Path, addons: list[Path] | None = None):
    return _modules().load_modules(core, addons or [], SERIES)


# --- (a) loader refusals: each message names the module -------------------------------------


def test_missing_dependency_is_refused_by_name(tmp_path):
    make_module(tmp_path, "alpha", depends=["ghost"])
    with pytest.raises(ImproperlyConfigured, match=r"alpha.*ghost"):
        load(tmp_path)


def test_dependency_cycle_is_refused_by_name(tmp_path):
    make_module(tmp_path, "alpha", depends=["beta"])
    make_module(tmp_path, "beta", depends=["alpha"])
    with pytest.raises(ImproperlyConfigured, match=r"cycle.*(alpha|beta)"):
        load(tmp_path)


def test_manifest_with_a_call_is_refused_and_never_runs(tmp_path):
    # A manifest is data; if it were evaluated, this call would write the marker file.
    marker = tmp_path / "ran"
    folder = make_module(tmp_path, "alpha")
    (folder / "__manifest__.py").write_text(
        f"{{'name': 'alpha', 'x': open({str(marker)!r}, 'w').write('x')}}"
    )
    with pytest.raises(ImproperlyConfigured, match="alpha"):
        load(tmp_path)
    assert not marker.exists()


def test_manifest_with_an_import_is_refused(tmp_path):
    folder = make_module(tmp_path, "alpha")
    (folder / "__manifest__.py").write_text("import os\n{'name': 'alpha'}")
    with pytest.raises(ImproperlyConfigured, match="alpha"):
        load(tmp_path)


def test_a_key_written_twice_in_a_manifest_is_refused(tmp_path):
    folder = make_module(tmp_path, "alpha")
    text = (folder / "__manifest__.py").read_text()
    (folder / "__manifest__.py").write_text(text.replace("{", "{'depends': [], ", 1))
    with pytest.raises(ImproperlyConfigured, match=r"alpha.*twice.*depends"):
        load(tmp_path)


def test_same_module_name_in_two_places_is_refused(tmp_path):
    core, addons = tmp_path / "core", tmp_path / "addons"
    make_module(core, "base")
    make_module(addons, "base")  # an add-on named like a core module
    with pytest.raises(ImproperlyConfigured, match=r"base.*(twice|duplicate|already)"):
        load(core, [addons])


ODOO_KEYS: dict[str, Any] = {
    "category": "Tools",
    "website": "https://example.com",
    "images": [],
    "installable": True,
    "application": False,
    "auto_install": False,
    "external_dependencies": {},
    "maintainer": "x",
    "price": 1,
    "currency": "EUR",
    "live_test_url": "https://example.com",
    "description": "d",
    "sequence": 3,
    "data": [],
    "demo": [],
    "assets": {},
}


def test_odoo_manifest_keys_load_without_a_warning(tmp_path, caplog):
    make_module(tmp_path, "alpha", **ODOO_KEYS)
    with caplog.at_level("WARNING", logger="shiso.modules"):
        assert [m.name for m in load(tmp_path)] == ["alpha"]
    assert caplog.records == []


def test_unknown_manifest_key_is_refused_naming_module_and_key(tmp_path):
    make_module(tmp_path, "alpha", colour="blue")
    with pytest.raises(_modules().ModuleError, match=r"alpha.*colour"):
        load(tmp_path)


def test_missing_required_key_is_refused(tmp_path):
    make_module(tmp_path, "alpha", summary=_MISSING)
    with pytest.raises(ImproperlyConfigured, match=r"alpha.*summary"):
        load(tmp_path)


def test_version_series_must_match_shiso(tmp_path):
    make_module(tmp_path, "alpha", version="9.9.0.0.1")
    with pytest.raises(ImproperlyConfigured, match=r"alpha.*9\.9"):
        load(tmp_path)


def test_apps_entry_must_be_a_django_app_folder(tmp_path):
    folder = make_module(tmp_path, "alpha", apps=["real"])
    (folder / "plain_dir").mkdir()
    (folder / "__manifest__.py").write_text(
        (folder / "__manifest__.py").read_text().replace("'real'", "'real', 'plain_dir'")
    )
    with pytest.raises(ImproperlyConfigured, match=r"alpha.*plain_dir"):
        load(tmp_path)


def test_apps_entry_must_stay_inside_the_module(tmp_path):
    make_module(tmp_path, "other")  # a real app folder, reachable as "../other"
    make_module(tmp_path, "alpha", apps=["../other"])
    with pytest.raises(ImproperlyConfigured, match=r"alpha.*\.\./other"):
        load(tmp_path)


def test_valid_modules_load_in_dependency_order_with_app_paths(tmp_path):
    make_module(tmp_path, "alpha", depends=["beta"])
    make_module(tmp_path, "beta", apps=["one", "two"])
    loaded = load(tmp_path)
    assert [m.name for m in loaded] == ["beta", "alpha"]
    assert [a for m in loaded for a in m.apps] == ["beta.one", "beta.two", "alpha"]


# --- (b) order and settings ------------------------------------------------------------------


def test_installed_apps_hold_the_shiso_apps_in_manifest_order_after_third_party():
    ours = ("base.", "fleet.")
    shiso = [
        a
        for a in settings.INSTALLED_APPS
        if a.startswith(ours)
        or a
        in (
            "mail",
            "discovery",
            "monitoring",
            "server_config",
            "workflows",
            "source",
            "backup",
            "deploy",
        )
    ]
    assert shiso == [
        "base.tenancy",
        "base.accounts",
        "base.audit",
        "base.view_engine",
        "base.modules",
        "base.configuration",
        "base.vault",
        "base.mail_server",
        "base.backup_storage",
        "base.runner",
        "mail",
        "fleet.agents",
        "fleet.operations",
        "discovery",
        "monitoring",
        "server_config",
        "source",
        "workflows",
        "backup",
        "deploy",
    ]
    first = settings.INSTALLED_APPS.index(shiso[0])
    assert settings.INSTALLED_APPS[first:] == shiso  # nothing third-party after ours


def test_app_labels_are_unchanged():
    from django.apps import apps

    labels = [c.label for c in apps.get_app_configs() if c.name in settings.INSTALLED_APPS[-20:]]
    assert labels == [
        "tenancy",
        "accounts",
        "audit",
        "view_engine",
        "modules",
        "configuration",
        "vault",
        "mail_server",
        "backup_storage",
        "runner",
        "mail",
        "agents",
        "operations",
        "discovery",
        "monitoring",
        "server_config",
        "source",
        "workflows",
        "backup",
        "deploy",
    ]
    assert settings.AUTH_USER_MODEL == "accounts.User"


# --- (c) old top-level packages are gone -----------------------------------------------------


@pytest.mark.parametrize(
    "old", ["tenancy", "accounts", "audit", "view_engine", "agents", "operations"]
)
def test_old_top_level_packages_do_not_import(old):
    assert importlib.util.find_spec(old) is None


@pytest.mark.parametrize(
    "new",
    [
        "base.tenancy",
        "base.accounts",
        "base.audit",
        "base.view_engine",
        "fleet.agents",
        "fleet.operations",
        "discovery",
        "monitoring",
        "server_config",
        "source",
        "workflows",
        "backup",
        "shiso",
    ],
)
def test_module_packages_import(new):
    assert importlib.util.find_spec(new) is not None


# --- (d) every module documents itself (D15) -------------------------------------------------


def _core_modules() -> Any:
    return _modules().load_modules(PLATFORM, [], SERIES)


def test_core_modules_are_the_five_from_the_map():
    assert [m.name for m in _core_modules()] == [
        "base",
        "mail",
        "fleet",
        "discovery",
        "monitoring",
        "server_config",
        "source",
        "workflows",
        "backup",
        "deploy",
    ]


def test_every_core_module_has_readme_description_page_and_icon():
    missing = [
        f"{m.name}/{rel}"
        for m in _core_modules()
        for rel in ("README.md", "static/description/index.html", "static/description/icon.svg")
        if not (m.path / rel).is_file()
    ]
    assert missing == []


def test_a_data_file_the_manifest_lists_but_is_missing_stops_startup(tmp_path: Path) -> None:
    make_module(tmp_path, "ghost", data=["views/missing.xml"])
    with pytest.raises(_modules().ModuleError, match=r"ghost.*views/missing\.xml"):
        _modules().load_modules(tmp_path / "none", [tmp_path], SERIES)
