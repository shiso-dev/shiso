"""A file replaced on disk is read again; an unchanged file is parsed once (owner, 17 Dec).

The caches of parsed XML are keyed by the file's identity (path, mtime, size), so an add-on
replaced while the web process runs shows its new changes without `xml_views.clear()`.
"""

import os
from pathlib import Path

from lxml import etree

from base.modules.changes import module_changes
from base.tests.test_modules_modifies import add_on, of

VIEW = "views/example_views.xml"
PERMISSIONS = "security/example_permissions.xml"


def replace(path: Path, text: str) -> None:
    """New content of a different size, and an mtime a second later, so neither resolution of
    the file system nor a same-size edit can hide the change."""
    before = path.stat().st_mtime_ns
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(before + 10**9, before + 10**9))


def test_a_replaced_view_file_shows_its_new_rows_without_clear(tmp_path):
    module = add_on(tmp_path)
    (view,) = of(module_changes(module), "view")
    assert view.detail == ("after //field[@name='name']",)
    path = module.path / VIEW
    replace(path, path.read_text(encoding="utf-8").replace("after", "before") + "\n<!-- more -->")
    (view,) = of(module_changes(module), "view")
    assert view.detail == ("before //field[@name='name']",)


def test_a_replaced_permission_file_shows_the_new_permission_name(tmp_path):
    module = add_on(tmp_path)
    assert {c.target for c in of(module_changes(module), "permission")} == {"example_power"}
    path = module.path / PERMISSIONS
    replace(path, path.read_text(encoding="utf-8").replace("example_power", "example_energy_x"))
    chips = of(module_changes(module), "permission")
    assert {c.target for c in chips} == {"example_energy_x"}


def test_unchanged_files_are_parsed_once_across_two_reads(tmp_path, monkeypatch):
    module = add_on(tmp_path)
    parsed: list[str] = []
    real = etree.parse

    def counting(source, *args, **kwargs):
        if str(source).startswith(str(module.path)):
            parsed.append(str(source))
        return real(source, *args, **kwargs)

    monkeypatch.setattr(etree, "parse", counting)
    module_changes(module)
    assert parsed, "the add-on's files were not read at all"
    parsed.clear()
    module_changes(module)
    assert parsed == []


def test_a_same_size_edit_a_second_later_is_read_again(tmp_path):
    module = add_on(tmp_path)
    assert {c.target for c in of(module_changes(module), "permission")} == {"example_power"}
    path = module.path / PERMISSIONS
    before = path.stat().st_mtime_ns
    text = path.read_text(encoding="utf-8").replace("example_power", "example_poweX")
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(before + 10**9, before + 10**9))
    assert {c.target for c in of(module_changes(module), "permission")} == {"example_poweX"}


def test_a_changed_size_with_the_old_mtime_is_read_again(tmp_path):
    module = add_on(tmp_path)
    assert {c.target for c in of(module_changes(module), "permission")} == {"example_power"}
    path = module.path / PERMISSIONS
    before = path.stat().st_mtime_ns
    path.write_text(path.read_text(encoding="utf-8").replace("example_power", "example_energy_x"))
    os.utime(path, ns=(before, before))
    assert {c.target for c in of(module_changes(module), "permission")} == {"example_energy_x"}
