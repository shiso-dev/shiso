"""A client action that no menu entry opens is not a page of Settings: nobody would reach it."""

from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from base.configuration import declarations

from .test_settings_page_check import PAGE, SETTING


def test_a_page_without_a_menu_entry_does_not_count(tmp_path):
    action, _ = PAGE.format(name="widgets").split("<menuitem")
    data = f"<odoo>{SETTING.format(more='')}{action}</odoo>"
    (tmp_path / "data.xml").write_text(data, encoding="utf-8")
    manifest = {"name": "gadgets", "depends": ["base"], "data": ["data.xml"]}
    module = SimpleNamespace(name="gadgets", path=tmp_path, manifest=manifest, apps=())
    with pytest.raises(ImproperlyConfigured, match="sample.memory_mb.*0 pages"):
        declarations.check_pages([*settings.SHISO_MODULES, module])
