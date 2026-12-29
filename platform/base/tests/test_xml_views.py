"""XML views, menus and actions (MOD2 part 1a, decision 0161).

(a) the converted `tenancy` screens equal the snapshot taken from the Python declarations;
(b) errors name `path:line`; (c) inheritance works like Odoo; (d) parsing is safe; (e) manifest
`data` order. The add-ons in (b) to (e) are small module folders in tmp_path.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from lxml import etree

from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.tenancy_snapshot import (
    DATA,
    SERVERS_RENAMES,
    by_entry,
    dump,
    entries,
    renamed,
    renamed_menu,
    settle_cards,
    views_snapshot,
)
from base.view_engine.declarations import Chatter, Field, walk
from base.view_engine.registry import declarations

PLATFORM = Path(__file__).resolve().parents[2]
ROLES = ("administrator", "developer", "functional_consultant", "mixed")


def person(world: Any, role: str) -> User:
    if role == "administrator":
        return make_admin("nav-admin")
    user = make_user(f"nav-{role}")
    Grant.objects.create(
        user=user,
        role=Role.objects.get(key="functional_consultant" if role == "mixed" else role),
        client=world.a,
    )
    if role == "mixed":
        Grant.objects.create(user=user, role=Role.objects.get(key="developer"), project=world.a1)
    return user


# (a) Same screens -----------------------------------------------------------------------------


RENAMES = json.loads((DATA / "tenancy_renames.json").read_text(encoding="utf-8"))
ACCOUNTS_RENAMES = json.loads((DATA / "accounts_renames.json").read_text(encoding="utf-8"))
OLD_MENU = json.loads((DATA / "tenancy_menu.json").read_text(encoding="utf-8"))
OLD_VIEWS = json.loads((DATA / "tenancy_views.json").read_text(encoding="utf-8"))


def test_tenancy_declarations_equal_the_part_1a_snapshot_after_the_rename_map():
    expected, used = renamed(OLD_VIEWS, RENAMES)
    taken = json.loads(dump(views_snapshot(declarations())))
    # Part 2c-views: actions follow the order of the nodes that name them (a higher module's
    # `project.adopt` comes first), and `environment.operations`, which no node named and the
    # answer never sent, is not declared.
    for declaration in (*taken.values(), *expected.values()):
        declaration["actions"] = sorted(declaration["actions"], key=lambda a: a["key"])
    expected["tenancy.Environment"]["actions"] = []
    settle_cards(expected)
    # A record's own page also carries its own values of settings.
    for name in ("Client", "Project"):
        page = f"base.tenancy.api.{name}DetailSerializer"
        expected[f"tenancy.{name}"]["detail_serializer"] = page
    assert dump(taken) == dump(expected)
    unused = entries(RENAMES)[0] - used
    assert not unused, f"rename entries that matched nothing: {sorted(unused)}"
    tenancy = PLATFORM / "base" / "tenancy"
    assert not (tenancy / "views_ui.py").exists() and not (tenancy / "navigation.py").exists()
    assert (tenancy / "views" / "tenancy_menus.xml").is_file()


@pytest.mark.django_db
def test_tenancy_menu_equals_the_part_1a_snapshot_after_the_rename_map_for_every_role(world):
    expected, used = renamed_menu(OLD_MENU, RENAMES)
    expected, _ = renamed_menu(expected, ACCOUNTS_RENAMES)  # the Settings group moved in part 2a
    expected, _ = renamed_menu(expected, SERVERS_RENAMES)  # Servers moved in part 2b and 2c
    trees = {}
    for role in ROLES:
        response = api_as(person(world, role)).get("/api/v1/navigation?version=2")
        assert response.status_code == 200
        trees[role] = response.json()
    assert dump(by_entry(trees)) == dump(by_entry(expected))
    assert used == entries(RENAMES)[1]


def test_node_keys_are_names_and_menu_keys_are_the_full_ids():
    from base.view_engine import xml_views

    for model in xml_views.load().models.values():
        for node in (*walk(model.list), *walk(model.form)):
            if hasattr(node, "field"):
                # two related lists of one record read its id: each is named after its list too
                name = node.field
                if isinstance(node, Field) and node.target_filter:
                    name = f"{node.field}.{node.route[1:]}"
                assert node.key == name
            if hasattr(node, "action"):
                # a second button of one action (a look per record state) is `action:kind`
                assert node.key.split(":")[0] == node.action
    tenancy = PLATFORM / "base" / "tenancy" / "views"
    assert " key=" not in "".join(p.read_text(encoding="utf-8") for p in tenancy.glob("*.xml"))
    menus = etree.parse(str(tenancy / "tenancy_menus.xml")).getroot()
    ids = [m.get("id") for m in menus.iter("menuitem")]
    group = next(g for g in xml_views.load().groups if g.key == "base.menu_projects")
    keys = [group.key, *(item.key for item in group.items if item.key.startswith("base."))]
    assert keys == [f"base.{i}" for i in ids]


def test_hooks_of_other_apps_apply_on_top_of_the_xml_screens():
    project = declarations()["tenancy.Project"]
    assert project.workspace is not None
    assert "project.adopt" in {a.key for a in project.actions}
    assert "tenancy.Environment" in declarations()


def test_base_alone_loads_the_person_and_role_forms_without_a_chatter():
    models = build().models
    for model in ("accounts.User", "accounts.Role"):
        nodes = list(walk(models[model].form))
        assert nodes
        assert not [n for n in nodes if isinstance(n, Chatter)]
        assert "clear_history" not in {getattr(n, "action", "") for n in nodes}


# Helpers for add-ons --------------------------------------------------------------------------


def Module(name: str, path: Path, manifest: dict[str, Any], apps: tuple[str, ...]) -> Any:
    """What `shiso.modules.Module` holds; base code and tests cannot import `shiso`."""
    return SimpleNamespace(name=name, path=path, manifest=manifest, apps=apps)


def base_module() -> Any:
    return next(m for m in settings.SHISO_MODULES if m.name == "base")


def addon(tmp_path: Path, name: str, files: dict[str, str], depends: list[str] | None = None):
    from base.view_engine import xml_views

    xml_views.clear()  # the files are rewritten under the same path: drop what was parsed
    folder = tmp_path / name
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    manifest = {"name": name, "depends": depends or ["base"], "data": list(files)}
    return Module(name, folder, manifest, ())


def build(*modules: Any):
    from django.urls import get_resolver

    from base.view_engine import xml_views

    _ = get_resolver().url_patterns  # importing the URLs registers the model APIs

    return xml_views.build([base_module(), *modules])


def inherit(body: str, view: str = "base.tenancy_client_view_form", id: str = "ext") -> str:
    return f"""<odoo>
  <record id="{id}" model="ir.ui.view">
    <field name="inherit_id" ref="{view}"/>
    <field name="arch" type="xml">
      <data>
        {body}
      </data>
    </field>
  </record>
</odoo>
"""


def client_form_keys(built: Any) -> list[str]:
    return [node.key for node in walk(built.models["tenancy.Client"].form)]


# (c) Inheritance like Odoo --------------------------------------------------------------------


def ops(tag: str, name: str, position: str, inner: str) -> dict[str, str]:
    return {
        "xpath": f'<xpath expr="//{tag}[@name=\'{name}\']" position="{position}">{inner}</xpath>',
        "shorthand": f'<{tag} name="{name}" position="{position}">{inner}</{tag}>',
    }


@pytest.mark.parametrize("flavour", ["xpath", "shorthand"])
def test_positions_work_with_xpath_and_the_shorthand(tmp_path, flavour):
    new = '<field name="project_count" readonly="1"/>'
    plain = client_form_keys(build())
    at = plain.index("slug")
    expected = {
        "after": [*plain[: at + 1], "project_count", *plain[at + 1 :]],
        "before": [*plain[:at], "project_count", *plain[at:]],
        "replace": [*plain[:at], "project_count", *plain[at + 1 :]],
    }
    for position, keys in expected.items():
        module = addon(
            tmp_path / position,
            "ext",
            {"v.xml": inherit(ops("field", "slug", position, new)[flavour])},
        )
        assert client_form_keys(build(module)) == keys, position
    module = addon(
        tmp_path / "inside",
        "ext",
        {"v.xml": inherit(ops("group", "contact", "inside", new)[flavour])},
    )
    keys = client_form_keys(build(module))
    assert keys.index("project_count") == keys.index("website") + 1
    rename = '<attribute name="string">Handle</attribute>'
    module = addon(
        tmp_path / "attributes",
        "ext",
        {"v.xml": inherit(ops("field", "slug", "attributes", rename)[flavour])},
    )
    slug = next(n for n in walk(build(module).models["tenancy.Client"].form) if n.key == "slug")
    assert slug.label == "Handle"


def after_slug(name: str) -> str:
    return ops("field", "slug", "after", f'<field name="{name}" readonly="1"/>')["shorthand"]


def test_add_ons_change_one_view_in_dependency_then_name_order(tmp_path):
    b = addon(tmp_path, "bbb", {"v.xml": inherit(after_slug("environment_count"))})
    a = addon(tmp_path, "aaa", {"v.xml": inherit(after_slug("project_count"))})
    for given in ([b, a], [a, b]):  # discovery order must not matter
        keys = client_form_keys(build(*given))
        assert keys[keys.index("slug") + 1 :][:2] == ["environment_count", "project_count"], given


def test_dependency_order_beats_name_order(tmp_path):
    from base.view_engine.xml_views import fixed_order

    def module(name: str, *depends: str) -> Any:
        return Module(name, tmp_path / name, {"name": name, "depends": list(depends)}, ())

    names = [m.name for m in fixed_order([module("a", "c"), module("c"), module("b")])]
    assert names == ["b", "c", "a"]


def test_files_of_one_module_apply_in_manifest_data_order(tmp_path):
    files = {
        "two.xml": inherit(after_slug("environment_count"), id="t"),
        "one.xml": inherit(after_slug("project_count"), id="o"),
    }
    keys = client_form_keys(build(addon(tmp_path, "ext", files)))
    assert keys[keys.index("slug") + 1 :][:2] == [
        "project_count",
        "environment_count",
    ]  # `two.xml` is applied first


# (b) Errors name the file and the line --------------------------------------------------------

NEWLINE = "\n"
MENU = """<odoo>
  <menuitem id="m" name="X" {attrs}/>
</odoo>
"""
DUP = """<odoo>
  <record id="same" model="ir.ui.view">
    <field name="inherit_id" ref="base.tenancy_client_view_form"/>
    <field name="arch" type="xml"><data/></field>
  </record>
  <record id="same" model="ir.ui.view">
    <field name="inherit_id" ref="base.tenancy_client_view_form"/>
    <field name="arch" type="xml"><data/></field>
  </record>
</odoo>
"""
CONTACT = '<xpath expr="//group[@name=\'contact\']" position="inside">{}</xpath>'
IN_FORM = '<xpath expr="/form" position="inside">{}</xpath>'
# case -> (file text, text on the line the message must name)
ERRORS = {
    "unknown tag": (inherit(CONTACT.format("\n<bogus name='x'/>")), "<bogus"),
    "unknown attribute": (
        inherit(CONTACT.format('\n<field name="city" bogus="1"/>')),
        'bogus="1"',
    ),
    "unknown field": (inherit(CONTACT.format('\n<field name="nope"/>')), '"nope"'),
    "unknown widget": (
        inherit(CONTACT.format('\n<field name="city" widget="nope"/>')),
        'widget="nope"',
    ),
    "xpath matches nothing": (
        inherit('<xpath expr="//field[@name=\'zzz\']" position="after"/>'),
        "<xpath",
    ),
    "shorthand matches nothing": (inherit('<field name="zzz" position="after"/>'), 'name="zzz"'),
    "unknown attribute on a group icon": (
        inherit(
            '<xpath expr="//workspace" position="inside">'
            '\n<group_icon value="production" icon="globe" bogus="1"/></xpath>',
            view="base.tenancy_project_view_workspace",
        ),
        'bogus="1"',
    ),
    "key attribute on a field": (
        inherit(CONTACT.format(NEWLINE + '<field name="project_count" key="x"/>')),
        'key="x"',
    ),
    "key attribute on a menuitem": (MENU.format(attrs='key="x"'), "<menuitem"),
    "option tag in a group-by filter": (
        inherit(
            '<xpath expr="//filter[@name=\'kind\']" position="inside">'
            + NEWLINE
            + '<option value="production" string="Live"/></xpath>',
            view="base.tenancy_environment_view_search",
        ),
        "<option",
    ),
    "chatter in a group": (inherit(CONTACT.format("\n<chatter/>")), "<chatter/>"),
    "chatter with an attribute": (
        inherit(IN_FORM.format('\n<chatter name="x"/>')),
        "<chatter",
    ),
    "duplicate id": (DUP, None),
    "missing inherit_id": (inherit("<data/>", view="base.nothing"), 'ref="base.nothing"'),
    "menu action missing": (
        MENU.format(attrs='parent="base.menu_projects" action="nothing"'),
        "<menuitem",
    ),
    "menu parent missing": (
        MENU.format(attrs='parent="nothing" action="base.tenancy_project_action"'),
        "<menuitem",
    ),
}


@pytest.mark.parametrize("case", ERRORS)
def test_startup_refuses_and_names_path_and_line(tmp_path, case):
    text, marker = ERRORS[case]
    module = addon(tmp_path, "bad", {"views/bad.xml": text})
    with pytest.raises(ImproperlyConfigured) as caught:
        build(module)
    lines = text.splitlines()
    if marker is None:  # the second record with the same id
        line = [i for i, t in enumerate(lines, 1) if "<record" in t][1]
    else:
        line = next(i for i, t in enumerate(lines, 1) if marker in t)
    assert f"bad/views/bad.xml:{line}" in str(caught.value).replace("\\", "/"), case


def test_a_form_refuses_the_old_activity_attribute(tmp_path):
    old = '<attribute name="activity">0</attribute>'
    text = inherit(f'<xpath expr="/form" position="attributes">{old}</xpath>')
    with pytest.raises(ImproperlyConfigured, match="unknown attribute 'activity' on <form>"):
        build(addon(tmp_path, "bad", {"v.xml": text}))


def test_the_chatter_stays_last_when_an_add_on_appends_to_the_form(tmp_path):
    more = '<chatter/><group name="more" string="More"><field name="project_count"/></group>'
    module = addon(tmp_path, "ext", {"v.xml": inherit(IN_FORM.format(more))})
    children = build(module).models["tenancy.Client"].form.children
    assert [n.key for n in children][-2:] == ["more", "chatter"]


# (d) Safe parsing -----------------------------------------------------------------------------


def test_the_parser_does_not_resolve_entities_or_touch_the_network(tmp_path):
    from base.view_engine.xml_views import make_parser

    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")
    for declaration in (
        '<!ENTITY x "INLINE-VALUE">',
        f'<!ENTITY x SYSTEM "{secret.as_uri()}">',
        '<!ENTITY x SYSTEM "http://127.0.0.1:9/never">',
    ):
        text = f"<!DOCTYPE a [{declaration}]><a>&x;</a>"
        try:
            root = etree.fromstring(text.encode(), make_parser())
        except etree.XMLSyntaxError:
            continue  # refused
        text = "".join(root.itertext()) + etree.tostring(root).decode()
        assert "SECRET" not in text and "INLINE-VALUE" not in text  # the entity stays unresolved


def test_a_file_with_an_entity_is_refused_or_not_resolved(tmp_path):
    (tmp_path / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    uri = (tmp_path / "secret.txt").as_uri()
    text = f"""<?xml version="1.0"?>
<!DOCTYPE odoo [<!ENTITY x SYSTEM "{uri}">]>
<odoo>
  <record id="ext" model="ir.ui.view">
    <field name="inherit_id" ref="base.tenancy_client_view_form"/>
    <field name="arch" type="xml"><data>
      <field name="slug" position="attributes"><attribute name="string">&x;</attribute></field>
    </data></field>
  </record>
</odoo>
"""
    module = addon(tmp_path, "ent", {"v.xml": text})
    try:
        built = build(module)
    except ImproperlyConfigured as exc:
        assert "ent/v.xml" in str(exc).replace("\\", "/")
        return
    slug = next(n for n in walk(built.models["tenancy.Client"].form) if n.key == "slug")
    assert "SECRET" not in slug.label


# (e) Manifest data ----------------------------------------------------------------------------


def test_build_stops_on_a_listed_file_that_does_not_exist_and_names_the_module(tmp_path):
    # The same refusal at manifest reading is tested in tests/test_modules.py.
    module = Module("ghost", tmp_path / "ghost", {"name": "ghost", "data": ["views/m.xml"]}, ())
    with pytest.raises(ImproperlyConfigured, match=r"ghost.*views/m\.xml"):
        build(module)


def test_two_nodes_with_one_name_in_a_view_are_refused_naming_both_lines(tmp_path):
    text = inherit(CONTACT.format(f'{NEWLINE}<field name="city"/>'))
    with pytest.raises(ImproperlyConfigured) as caught:
        build(addon(tmp_path, "bad", {"views/bad.xml": text}))
    line = next(i for i, t in enumerate(text.splitlines(), 1) if 'name="city"' in t)
    message = str(caught.value).replace("\\", "/")
    # the add-on's line, and the line in the core form where the name was first used
    assert (
        f"bad/views/bad.xml:{line}" in message
        and "base/tenancy/views/tenancy_client_views.xml:" in message
    )


# (f) Labels of group-by values come from the model -----------------------------------------------


def test_group_by_labels_come_from_the_model_choices():
    from base.tenancy.models import Environment
    from base.view_engine import xml_views

    kind = next(
        g for g in xml_views.load().models["tenancy.Environment"].list.group_by if g.key == "kind"
    )
    assert kind.labels == {
        str(v): str(label) for v, label in Environment._meta.get_field("kind").flatchoices
    }
    assert "<option" not in "".join(
        p.read_text(encoding="utf-8")
        for p in (PLATFORM / "base" / "tenancy" / "views").glob("*.xml")
    )


def test_a_group_by_label_changes_when_the_model_choice_label_changes(monkeypatch):
    from base.tenancy.models import Environment
    from base.view_engine import xml_views

    field = Environment._meta.get_field("kind")
    monkeypatch.setattr(field, "choices", [("production", "Live"), *list(field.flatchoices)[1:]])
    labels = xml_views.build(settings.SHISO_MODULES).models["tenancy.Environment"].list.group_by
    assert next(g for g in labels if g.key == "kind").labels["production"] == "Live"


# (e) The view checks name path and line like the loader does ------------------------------------

BUTTON = '<xpath expr="//header" position="inside">\n<button name="other" invisible="{}"/></xpath>'
CHECKED = {
    "unknown field in a button's invisible": (
        BUTTON.format("[('nope', '=', 1)]"),
        "invisible=\"[('nope'",
    ),
    "unknown widget": (
        CONTACT.format('\n<field name="city" widget="nope"/>'),
        'widget="nope"',
    ),
}


@pytest.mark.parametrize("case", CHECKED)
def test_view_check_errors_name_path_and_line(tmp_path, case):
    from base.view_engine import checks

    body, marker = CHECKED[case]
    text = inherit(body)
    module = addon(tmp_path, "bad", {"views/x.xml": text})
    line = next(i for i, t in enumerate(text.splitlines(), 1) if marker in t)
    try:
        built = build(module)
    except ImproperlyConfigured as exc:  # the loader already refuses: same format
        assert f"bad/views/x.xml:{line}" in str(exc).replace("\\", "/")
        return
    errors = [e for d in built.models.values() for e in checks.validate(d, built.models)]
    expected = f"bad/views/x.xml:{line}: Unknown visibility"
    assert any(expected in e.replace("\\", "/") for e in errors), errors
