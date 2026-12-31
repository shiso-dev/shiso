"""At start, every subject that settings name has exactly one page in Settings; a module brings it
with its data files alone."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured

from base.configuration import declarations
from base.view_engine import xml_views

SETTING = """
<record id="configuration_setting_memory_mb" model="configuration.Setting">
  <field name="key">gadgets.memory_mb</field>
  <field name="label">Memory (MB)</field>
  <field name="help">How much memory it may use.</field>
  <field name="type">int</field>
  <field name="default">2048</field>
  <field name="section">widgets</field>
  {more}
</record>"""

PAGE = """
<record id="gadgets_action_{name}" model="ir.actions.client">
  <field name="name">{name}</field>
  <field name="tag">settings_section</field>
  <field name="path">/settings/{name}</field>
  <field name="context">{{'section': 'widgets'}}</field>
</record>
<menuitem id="gadgets_menu_{name}" name="{name}" parent="base.menu_settings"
          action="gadgets_action_{name}" groups="administrator"/>"""

BY_TYPE = """<field name="environment_types" eval="['production', 'staging']"/>"""


def gadgets(tmp_path: Path, *pages: str, more: str = "") -> list[Any]:
    """The installed modules and one more, made here."""
    records = SETTING.format(more=more) + "".join(PAGE.format(name=name) for name in pages)
    (tmp_path / "data.xml").write_text(f"<odoo>{records}</odoo>", encoding="utf-8")
    manifest = {"name": "gadgets", "depends": ["base"], "data": ["data.xml"]}
    module = SimpleNamespace(name="gadgets", path=tmp_path, manifest=manifest, apps=())
    return [*django_settings.SHISO_MODULES, module]


def refusal(modules: list[Any]) -> str:
    with pytest.raises(ImproperlyConfigured) as raised:
        declarations.check_pages(modules)
    return str(raised.value)


def test_the_installed_modules_have_one_page_for_each_subject():
    declarations.check_pages(django_settings.SHISO_MODULES)


def test_a_module_brings_its_page_with_its_data_files_alone(tmp_path):
    modules = gadgets(tmp_path, "widgets")
    declarations.check_pages(modules)
    items = [item for group in xml_views.build(modules).groups for item in group.items]
    (item,) = [i for i in items if i.route == "/settings/widgets"]
    assert (item.tag, dict(item.parameters)) == ("settings_section", {"section": "widgets"})


@pytest.mark.parametrize("pages", [(), ("widgets", "widgets_again")], ids=["none", "two"])
def test_a_subject_without_exactly_one_page_is_refused_by_name(tmp_path, pages):
    said = refusal(gadgets(tmp_path, *pages))
    for name in ("gadgets.memory_mb", "widgets", "gadgets"):
        assert name in said


def test_a_page_cannot_show_a_value_that_differs_by_environment_type_yet(tmp_path):
    said = refusal(gadgets(tmp_path, "widgets", more=BY_TYPE))
    for name in ("gadgets.memory_mb", "widgets", "gadgets", "environment type"):
        assert name in said


def test_shiso_does_not_start_with_a_subject_that_has_no_page(tmp_path, settings):
    settings.SHISO_MODULES = gadgets(tmp_path)
    with pytest.raises(ImproperlyConfigured, match="gadgets.memory_mb"):
        apps.get_app_config("configuration").ready()
