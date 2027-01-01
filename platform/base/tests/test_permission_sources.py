"""One source for permissions (MOD3 part 2, decision 0167).

(a) the role form is built from the permission records; (b) an add-on permission shows on it with
no view change; (c) level choices come from the level records only; (d) a permission that moved to
the module that reads it keeps its stored grants, its access answers and its external IDs.
"""

import ast
import json
import os
import re
from dataclasses import asdict
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts import level_sets, permission_files
from base.accounts.models import ExternalId, PersonCapability, RoleCapability
from base.tests.test_permission_files import (
    REFUND,
    addon,
    base_module,
    form_inputs,
    permissions_file,
    role_data,
)
from base.view_engine import xml_views

LAYOUT = Path(__file__).parent / "data" / "role_views_snapshot.json"
WRITE = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))
ROLE_VIEWS = Path(__file__).parents[1] / "accounts" / "views" / "accounts_role_views.xml"
MOVED = {
    "discovery": {"adopt_inventory"},
    # fleet reads hosts and logs; manage_servers is new with the setup of a server
    "fleet": {"add_servers", "discover_hosts", "manage_servers", "view_logs"},
    "monitoring": {"receive_alerts", "take_over_incidents"},  # receive_alerts is new (0170)
    "mail": {"mail_clear_history"},  # new with the chatter
}


def layouts(modules: Any = None) -> dict[str, Any]:
    xml_views.load()  # imports the model APIs the views check
    views = xml_views.build(modules or settings.SHISO_MODULES).models["accounts.Role"]

    def without_source(items: list[tuple[str, Any]]) -> dict[str, Any]:
        # not where a node came from, nor an attribute that came later and is left unset here
        later = ("confirm_fields", "final", "help_field", "input_field")
        return {k: v for k, v in items if k != "source" and (k not in later or v)}

    shape = {
        "form": asdict(views.form, dict_factory=without_source),
        "list": asdict(views.list, dict_factory=without_source),
    }
    result: dict[str, Any] = json.loads(json.dumps(shape, default=str))
    return result


# (a) The role form comes from the records ----------------------------------------------------


CONTROL_SERVICES = {
    "field": "restart_service",
    "key": "restart_service",
    "label": "Control services",
    "help": "Restart, start and stop an environment's Odoo service. At Can request, somebody "
    "else has to approve it.",
}


def show_control_services(node: Any) -> None:
    """What the role form gained when `restart_service` got `shown`: the heading "Backups and
    servers" with this one permission, before "Administration"."""
    if isinstance(node, dict):
        for child in node.values():
            show_control_services(child)
    if not isinstance(node, list):
        return
    for index, child in enumerate(node):
        if isinstance(child, dict) and child.get("label") == "Administration":
            field = dict(child["children"][0], **CONTROL_SERVICES)
            group = dict(child, label="Backups and servers", children=[field])
            child["key"] = "levels.2"
            node.insert(index, group)
            return
        show_control_services(child)


def test_the_role_form_and_list_equal_the_part_1_snapshot():
    now = json.dumps(layouts(), indent=1, sort_keys=True) + "\n"
    if WRITE:
        LAYOUT.write_text(now, encoding="utf-8")
    expected = json.loads(LAYOUT.read_text(encoding="utf-8"))
    show_control_services(expected)
    columns = expected["list"]["children"]
    at = next(i for i, c in enumerate(columns) if c["field"] == "manage_servers_label")
    key = "restart_service_label"
    columns.insert(at + 1, dict(columns[at], field=key, key=key, label="Control services"))
    assert now == json.dumps(expected, indent=1, sort_keys=True) + "\n"


def test_no_permission_text_is_left_in_the_role_views():
    # The list names its columns (one `<key>_label` field each); everything else stays without
    # permission text, and `test_screen_names.py` holds those columns to the records.
    column = r'<field name="\w+_label" string="[^"]*"(?: optional="hide")?/>'
    text = re.sub(column, "", ROLE_VIEWS.read_text("utf-8"))
    catalogue = permission_files.catalogue()
    leftovers = [
        word
        for p in catalogue.permissions.values()
        for word in (p.key, p.label, p.help, p.group)
        if word and word in text
    ]
    assert leftovers == []


# (b) An add-on permission appears with no view change ---------------------------------------


@pytest.mark.django_db
def test_an_add_on_permission_is_on_the_role_form_with_no_view_change(tmp_path, settings):
    module = addon(
        tmp_path,
        {
            "security/pay_permissions.xml": permissions_file(REFUND),
            "data/pay_data.xml": role_data(),
        },
    )
    settings.SHISO_MODULES = [*settings.SHISO_MODULES, module]
    xml_views.load()
    form = xml_views.build(settings.SHISO_MODULES).models["accounts.Role"].form
    assert form_inputs(form)[("Payments", "pay_refund")] == "Issue refunds"
    assert form_inputs(form) == {
        (group, key): label
        for group, caps in level_sets.SHOWN_GROUPS.items()
        for key, label in caps.items()
    }


# (c) Level keys come only from the level records --------------------------------------------------


def test_the_levels_have_no_second_list():
    assert not hasattr(RoleCapability, "Level")
    assert RoleCapability._meta.get_field("level").choices is None
    assert PersonCapability._meta.get_field("level").choices is None


def test_choices_equal_the_level_records():
    catalogue = permission_files.catalogue()
    for key, permission in catalogue.permissions.items():
        assert [level for level, _ in level_sets.choices(key)] == [
            level for level in catalogue.level_labels if level in permission.levels
        ]


@pytest.mark.django_db
def test_a_level_added_in_xml_is_a_choice_and_a_stored_level(tmp_path, settings):
    levels = """  <record id="pay_level_own" model="shiso.permission_level">
    <field name="key">own_team</field>
    <field name="name">Own team</field>
    <field name="help">Only the person's own team.</field>
  </record>
"""
    refund = REFUND.replace("'assigned', 'all'", "'own_team', 'all'")
    module = addon(
        tmp_path,
        {
            "security/pay_permissions.xml": permissions_file(levels + refund),
            "data/pay_data.xml": role_data()
            .replace('"assigned"', '"own_team"')
            .replace(">assigned<", ">own_team<"),
        },
    )
    settings.SHISO_MODULES = [*settings.SHISO_MODULES, module]
    assert ("own_team", "Own team") in level_sets.choices("pay_refund")
    from base.view_engine.data_files import load_data

    load_data()
    assert RoleCapability.objects.filter(capability="pay_refund", level="own_team").exists()


def test_the_levels_code_names_are_declared_by_the_records():
    assert {permission_files.ALL, permission_files.ASSIGNED} <= set(
        permission_files.catalogue().level_labels
    )


def test_a_missing_level_the_code_needs_stops_the_start(tmp_path):
    text = (base_module().path / "accounts/security/accounts_permissions.xml").read_text("utf-8")
    broken = re.sub(
        r'  <record id="shiso_permission_level_all".*?</record>\n', "", text, flags=re.S
    )
    assert broken != text
    module = addon(tmp_path, {"security/base_permissions.xml": broken}, name="base2")
    with pytest.raises(Exception, match="the code needs level 'all'"):
        permission_files.read([module])


# (d) Permissions live in the module that reads them -----------------------------------------------

MIGRATION = "base.accounts.migrations.0029_move_permission_external_ids"
MOVE_TO_FLEET = "base.accounts.migrations.0034_move_permission_records_to_fleet"
BEFORE = [("accounts", "0028_rename_discovery_keys")]
AFTER = [("accounts", "0029_move_permission_external_ids")]


def test_each_moved_permission_is_declared_by_the_module_that_reads_it():
    where: dict[str, str] = {}
    for module in settings.SHISO_MODULES:
        for rel in module.manifest.get("data", ()):
            if rel.endswith("_permissions.xml"):
                text = (module.path / rel).read_text(encoding="utf-8")
                for key in re.findall(r'name="key">(\w+)<', text):
                    where[key] = module.name
    for owner, keys in MOVED.items():
        assert {k: where.get(k) for k in keys} == {k: owner for k in keys}


def test_the_default_levels_of_a_moved_permission_are_in_its_own_module():
    for module in settings.SHISO_MODULES:
        for rel in module.manifest.get("data", ()):
            if rel.endswith("rolecapability_data.xml") or rel == "data/accounts_role_data.xml":
                text = (module.path / rel).read_text(encoding="utf-8")
                keys = set(re.findall(r'name="capability">(\w+)<', text))
                owned = MOVED.get(module.name, set())
                if module.name == "base":
                    assert not keys & {k for ks in MOVED.values() for k in ks}
                else:
                    assert keys == owned


def test_the_loaded_catalogue_is_unchanged_by_the_move():
    # the snapshot of part 1 (test_permission_files) holds the whole table; here the order of
    # the Administration heading, which now spans four modules
    group = [
        k
        for k, p in permission_files.catalogue().permissions.items()
        if p.group == "Administration"
    ]
    assert group == [
        "configure_access",
        "manage_connections",
        "discover_hosts",
        "adopt_inventory",
        "add_servers",
        "manage_servers",
        "mail_clear_history",
    ]


@pytest.mark.django_db(transaction=True)
def test_stored_external_ids_of_moved_permissions_move_forward_and_back():
    table = import_module(MIGRATION).MOVED
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        ExternalId.objects.all().delete()
        for name in table:
            ExternalId.objects.create(module="base", name=name, model="x", res_id="1")
        ExternalId.objects.create(
            module="base", name="accounts_role_developer", model="x", res_id="2"
        )

        MigrationExecutor(connection).migrate(AFTER)
        got = set(ExternalId.objects.values_list("module", "name"))
        assert got == {(new, name) for name, new in table.items()} | {
            ("base", "accounts_role_developer")
        }

        MigrationExecutor(connection).migrate(BEFORE)
        assert set(ExternalId.objects.values_list("module", "name")) == {
            *(("base", name) for name in table),
            ("base", "accounts_role_developer"),
        }
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db
def test_loading_after_the_move_keeps_stored_grants_and_makes_no_duplicates():
    from base.view_engine.data_files import load_data

    load_data()
    before = set(RoleCapability.objects.values_list("role__key", "capability", "level"))
    ids = ExternalId.objects.count()
    load_data()
    assert set(RoleCapability.objects.values_list("role__key", "capability", "level")) == before
    assert ExternalId.objects.count() == ids
    modules = dict(
        ExternalId.objects.filter(
            name__contains="rolecapability", name__endswith="_add_servers"
        ).values_list("name", "module")
    )
    assert set(modules.values()) == {"fleet"}


def test_the_migration_names_every_default_level_record_the_modules_now_ship():
    table = {
        **import_module(MIGRATION).MOVED,  # later moved to fleet by 0034
        **{n: "fleet" for n in import_module(MOVE_TO_FLEET).MOVED if "rolecapability" in n},
    }
    shipped = {}
    for module in settings.SHISO_MODULES:
        for rel in module.manifest.get("data", ()):
            if module.name in ("discovery", "fleet") and rel.endswith(
                "accounts_rolecapability_data.xml"
            ):
                text = (module.path / rel).read_text(encoding="utf-8")
                shipped.update(dict.fromkeys(re.findall(r'<record id="(\w+)"', text), module.name))
    moved = {n: m for n, m in shipped.items() if not n.endswith("_manage_servers")}  # never in base
    assert table == moved


def test_no_enum_of_permission_keys_comes_back_in_base():
    assert not hasattr(RoleCapability, "Capability")
    assert RoleCapability._meta.get_field("capability").choices is None
    assert PersonCapability._meta.get_field("capability").choices is None
    keys = set(permission_files.catalogue().permissions)
    base = Path(__file__).resolve().parents[1]
    for path in base.rglob("*.py"):
        if "migrations" in path.parts or "tests" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and any(
                "Choices" in ast.unparse(b) or "Enum" in ast.unparse(b) for b in node.bases
            ):
                named = {
                    n.value.value
                    for n in node.body
                    if isinstance(n, ast.Assign)
                    and isinstance(n.value, ast.Constant)
                    and n.value.value in keys
                }
                assert len(named) < 2, f"{path}:{node.lineno} lists permission keys {sorted(named)}"


def test_base_holds_no_refusal_text_of_a_moved_feature():
    text = (Path(__file__).parents[1] / "accounts" / "action_reasons.py").read_text("utf-8")
    assert not {"ADD_SERVERS", "DISCOVER_HOSTS"} & set(re.findall(r"^(\w+) =", text, re.M))
