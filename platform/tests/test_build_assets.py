"""`build_assets`: the manifest `assets` key becomes the entry list Vite builds from (0168)."""

import json
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from shiso.modules import load_modules
from tests.test_modules import SERIES, make_module


def _entries(tmp_path: Path, **manifest: object) -> list[str]:
    from base.view_engine.management.commands.build_assets import collect_entries

    make_module(tmp_path, "alpha", None, **manifest)
    return collect_entries(load_modules(tmp_path, [], SERIES))


def test_an_addon_with_assets_shows_up_in_the_entry_list(tmp_path):
    src = tmp_path / "alpha" / "static" / "src"
    src.mkdir(parents=True)
    (src / "widget.tsx").write_text("export {};")
    (src / "widget.test.tsx").write_text("export {};")
    (src / "style.css").write_text("")
    entries = _entries(tmp_path, assets={"web.assets_backend": ["alpha/static/src/**/*"]})
    assert entries == [str(src / "style.css"), str(src / "widget.tsx")]


def test_no_assets_means_no_entries(tmp_path):
    assert _entries(tmp_path) == []


@pytest.mark.parametrize(
    "pattern", ["../beta/static/x.ts", "alpha/../../x.ts", "beta/static/x.ts", "/etc/*"]
)
def test_a_path_outside_the_module_is_refused(tmp_path, pattern):
    (tmp_path / "beta" / "static").mkdir(parents=True)
    (tmp_path / "beta" / "static" / "x.ts").write_text("")
    with pytest.raises(CommandError, match="alpha"):
        _entries(tmp_path, assets={"web.assets_backend": [pattern]})


def test_a_symlink_out_of_the_module_is_refused(tmp_path):
    outside = tmp_path / "outside.ts"
    outside.write_text("")
    src = tmp_path / "alpha" / "static"
    make_module(tmp_path, "alpha", assets={"web.assets_backend": ["alpha/static/*"]})
    src.mkdir(parents=True)
    try:
        (src / "link.ts").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not available")
    from base.view_engine.management.commands.build_assets import collect_entries

    with pytest.raises(CommandError, match="alpha"):
        collect_entries(load_modules(tmp_path, [], SERIES))


def test_an_unknown_bundle_is_refused(tmp_path):
    with pytest.raises(CommandError, match="web.assets_frontend"):
        _entries(tmp_path, assets={"web.assets_frontend": ["alpha/static/src/*"]})


def test_the_command_writes_the_entry_file(tmp_path):
    out = tmp_path / "entries.json"
    call_command("build_assets", output=str(out))
    written = json.loads(out.read_text())
    assert written["entries"] == []  # core declares no assets yet
    assert set(written["modules"]) >= {"base"} and not any(written["modules"].values())
