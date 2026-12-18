"""Every refusal of the XML loader that quality packet 2 moved into its own step has a test.

Same method as `test_xml_views.py` (b): a small add-on module with one bad file; startup stops with
a message that names `module/path.xml:line` and the problem.
"""

import pytest
from django.core.exceptions import ImproperlyConfigured

from base.tests.test_xml_views import MENU, addon, base_module, build, inherit
from base.view_engine.registry import declarations


@pytest.fixture(autouse=True)
def screens_loaded():
    declarations()  # fills the model API registry the XML loader reads


ENV_FORM = "base.tenancy_environment_view_form"
ENV_SEARCH = "base.tenancy_environment_view_search"
DETAILS = '<xpath expr="//group[@name=\'details\']" position="inside">{}</xpath>'
SEARCH = '<xpath expr="//search" position="inside">{}</xpath>'
RECORD = '<odoo><record id="r" model="ir.ui.view"{attrs}>{body}</record></odoo>'
VIEW = '<odoo><record id="v" model="ir.ui.view">{}</record></odoo>'
WINDOW = """<odoo><record id="w2" model="ir.actions.act_window">
  <field name="name">X</field><field name="res_model">tenancy.Client</field>
  <field name="path">/c2</field></record></odoo>"""
ARCH = '<field name="arch" type="xml">{}</field>'
ITEM = (
    '<menuitem id="i" name="I" parent="base.menu_projects" action="base.tenancy_project_action"/>'
)

# case -> (file text, what the message says)
CASES = {
    "menu without an id": ("<odoo><menuitem name='X'/></odoo>", "<menuitem> needs an id"),
    "duplicate menu id": (
        "<odoo><menuitem id='m' name='X'/><menuitem id='m' name='Y'/></odoo>",
        "duplicate id 'm'",
    ),
    "menu change of an unknown menu": (
        "<odoo><menuitem id='base.nothing' name='X'/></odoo>",
        "unknown menu base.nothing",
    ),
    "menu active is not a boolean": (MENU.format(attrs='active="maybe"'), "active must be True"),
    "menu sequence is not a number": (
        MENU.format(attrs='sequence="x"'),
        "sequence must be a whole number",
    ),
    "menu with an icon the web build does not know": (
        MENU.format(attrs='web_icon="nope"'),
        "unknown web_icon 'nope'",
    ),
    "top-level menu with an action": (
        MENU.format(attrs='action="base.tenancy_project_action"'),
        "a top-level menuitem is a group and has no action",
    ),
    "submenu of a group without an action": (
        MENU.format(attrs='parent="base.menu_projects"'),
        "a submenu of a group needs an action",
    ),
    "submenu of an item that is active": (
        f'<odoo>{ITEM}<menuitem id="c" name="C" parent="i" '
        'action="base.tenancy_client_action"/></odoo>',
        "a submenu of an item must have active=False",
    ),
    "record with an unknown attribute": (
        RECORD.format(attrs=' bogus="1"', body=""),
        "unknown attribute 'bogus' on <record>",
    ),
    "record without a model": ('<odoo><record id="r"/></odoo>', "<record> needs an id"),
    "record with an unknown field": (
        RECORD.format(attrs="", body='<field name="bogus"/>'),
        "unknown field 'bogus'",
    ),
    "view without an arch": (
        RECORD.format(attrs="", body=f'<field name="inherit_id" ref="{ENV_FORM}"/>'),
        "a view needs an <arch> with one root tag",
    ),
    "xpath without an expression": (
        inherit('<xpath position="after"/>', ENV_FORM),
        "<xpath> takes expr and position only",
    ),
    "xpath that is not valid": (
        inherit('<xpath expr="//[" position="after"/>', ENV_FORM),
        "bad xpath",
    ),
    "replacing the root of a view": (
        inherit('<xpath expr="/form" position="replace"/>', ENV_FORM),
        "the root of a view cannot be replaced",
    ),
    "attributes without an attribute tag": (
        inherit('<xpath expr="//form" position="attributes"><bogus/></xpath>', ENV_FORM),
        "expected <attribute name=...>",
    ),
    "unknown position": (
        inherit('<xpath expr="//form" position="sideways"/>', ENV_FORM),
        "unknown position 'sideways'",
    ),
    "inheriting from an extension": (
        '<odoo><record id="a" model="ir.ui.view"><field name="inherit_id" ref="base.'
        + 'tenancy_environment_view_form"/><field name="arch" type="xml"><data/></field></record>'
        '<record id="b" model="ir.ui.view"><field name="inherit_id" ref="a"/>'
        '<field name="arch" type="xml"><data/></field></record></odoo>',
        "is not a primary view",
    ),
    "a flag that is not 1 or 0": (
        inherit(DETAILS.format('<field name="name" block="maybe"/>'), ENV_FORM),
        "block must be 1 or 0",
    ),
    "a notebook with an attribute": (
        inherit(DETAILS.format('<notebook bogus="1"/>'), ENV_FORM),
        "<notebook> takes no attributes",
    ),
    "a notebook with something other than pages": (
        inherit(DETAILS.format("<notebook><bogus/></notebook>"), ENV_FORM),
        "unknown tag <bogus> in <notebook>",
    ),
    "a button without a name": (
        inherit(DETAILS.format('<button string="x"/>'), ENV_FORM),
        "<button> needs a name",
    ),
    "a button with another class": (
        inherit(DETAILS.format('<button name="edit" class="weird"/>'), ENV_FORM),
        "class must be btn-primary",
    ),
    "a smart button without a name": (
        inherit(DETAILS.format('<smart_button string="x"/>'), ENV_FORM),
        "<smart_button> needs a name",
    ),
    "a field with optional set to show": (
        inherit(DETAILS.format('<field name="name" optional="show"/>'), ENV_FORM),
        "optional must be 'hide'",
    ),
    "a field without a name": (
        inherit(DETAILS.format('<field string="x"/>'), ENV_FORM),
        "<field> needs a name",
    ),
    "a search field with an attribute": (
        inherit(SEARCH.format('<field name="name" bogus="1"/>'), ENV_SEARCH),
        "only takes name",
    ),
    "a search field that is not searchable": (
        inherit(SEARCH.format('<field name="nope"/>'), ENV_SEARCH),
        "is not a search field of tenancy.Environment",
    ),
    "an unknown tag in a search view": (
        inherit(SEARCH.format("<bogus/>"), ENV_SEARCH),
        "unknown tag <bogus> in <search>",
    ),
    "a filter without a name": (
        inherit(SEARCH.format('<filter string="x"/>'), ENV_SEARCH),
        "<filter> needs a name",
    ),
    "a group-by with another context": (
        inherit(SEARCH.format('<filter name="z" string="Z" context="{\'a\': 1}"/>'), ENV_SEARCH),
        "context only takes group_by",
    ),
    "a group-by on an unknown field": (
        inherit(
            SEARCH.format('<filter name="z" string="Z" context="{\'group_by\': \'nope\'}"/>'),
            ENV_SEARCH,
        ),
        "has no field 'nope'",
    ),
    "a filter without a domain": (
        inherit(SEARCH.format('<filter name="z" string="Z"/>'), ENV_SEARCH),
        "a filter needs a domain or a group_by context",
    ),
    "a filter domain that is not a list": (
        inherit(SEARCH.format('<filter name="z" string="Z" domain="{}"/>'), ENV_SEARCH),
        "must be a list",
    ),
    "a second window action": (WINDOW, "needs exactly one window action, found 2"),
    "a view of a model without an API": (
        VIEW.format('<field name="model">nope.Nope</field>' + ARCH.format('<list name="l"/>')),
        "has no model API",
    ),
    "a second form of one model": (
        VIEW.format(
            '<field name="model">tenancy.Environment</field>'
            + ARCH.format('<form name="f2" string="X" title="name"/>')
        ),
        "has two form views",
    ),
    "a root tag that is not a view": (
        VIEW.format('<field name="model">tenancy.Environment</field>' + ARCH.format("<bogus/>")),
        "a view needs a model and a root tag",
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_startup_refuses_each_broken_file_with_its_message(tmp_path, case):
    text, message = CASES[case]
    module = addon(tmp_path, "bad", {"views/bad.xml": text})
    with pytest.raises(ImproperlyConfigured, match=r"\.xml:\d+") as caught:
        build(module)
    assert message in str(caught.value), case


def test_an_attribute_with_no_text_removes_it_and_the_screens_still_load(tmp_path):
    body = '<xpath expr="//field[@name=\'name\']" position="attributes">'
    module = addon(
        tmp_path,
        "ext",
        {"v.xml": inherit(body + '<attribute name="widget"></attribute></xpath>', ENV_FORM)},
    )
    assert "tenancy.Environment" in build(module).models
    assert base_module().name == "base"
