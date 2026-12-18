"""Permissions declared in XML (MOD3 part 1, decision 0167).

(a) the screens and the API answer as before the move; (b) XML errors name `path:line`;
(c) an add-on declares a permission and it shows up under its heading with its default levels.
The add-ons in (b) and (c) are small module folders in tmp_path.
"""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from base.accounts import level_sets, permission_files, person_permissions
from base.accounts.models import RoleCapability
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permissions_snapshot import FILE, dump, payloads, tables
from base.tests.u6c1_permissions_helpers import dev
from base.view_engine import xml_views
from base.view_engine.data_files import load_data
from base.view_engine.declarations import Group, Input, walk
from base.view_engine.registry import declarations

WRITE = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))


@pytest.fixture(autouse=True)
def screens_loaded():
    declarations()  # fills the model API registry the XML loader reads


# (a) Same answers --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_tables_and_payloads_equal_the_snapshot_taken_before_the_move(world):  # noqa: F811
    now = {**tables(), **payloads(api_as(make_admin()), dev(world))}
    if WRITE:
        FILE.write_text(dump(now), encoding="utf-8")
    assert dump(now) == FILE.read_text(encoding="utf-8")


def test_every_shown_permission_is_on_the_role_form_under_its_heading():
    form = xml_views.build(settings.SHISO_MODULES).models["accounts.Role"].form
    assert form_inputs(form) == {
        (group, key): label
        for group, caps in level_sets.SHOWN_GROUPS.items()
        for key, label in caps.items()
    }


def form_inputs(form: Any) -> dict[tuple[str, str], str]:
    return {
        (group.label, node.field): node.label
        for group in walk(form)
        if isinstance(group, Group) and group.label
        for node in group.children
        if isinstance(node, Input)
    }


def test_the_stored_key_of_a_permission_must_be_declared():
    with pytest.raises(Exception, match="not a permission any module declares"):
        permission_files.validate_key("nobody_declares_this")


# Helpers for add-ons -----------------------------------------------------------------------------


def addon(tmp_path: Path, files: dict[str, str], name: str = "pay") -> Any:
    folder = tmp_path / name
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    manifest = {"name": name, "depends": ["base"], "data": list(files)}
    return SimpleNamespace(name=name, path=folder, manifest=manifest, apps=())


def base_module() -> Any:
    return next(m for m in settings.SHISO_MODULES if m.name == "base")


def line_of(text: str, needle: str) -> int:
    return next(n for n, line in enumerate(text.splitlines(), 1) if needle in line)


def permissions_file(body: str) -> str:
    return f"""<odoo>
  <record id="pay_group" model="shiso.permission_group">
    <field name="name">Payments</field>
    <field name="sequence" eval="40"/>
  </record>
{body}
</odoo>
"""


REFUND = """  <record id="pay_permission_refund" model="shiso.permission">
    <field name="key">pay_refund</field>
    <field name="name">Issue refunds</field>
    <field name="group" ref="pay_group"/>
    <field name="help">Give a customer their money back.</field>
    <field name="levels" eval="['assigned', 'all']"/>
    <field name="shown" eval="True"/>
  </record>"""


def read_addon(tmp_path: Path, text: str) -> permission_files.Catalogue:
    return permission_files.read(
        [base_module(), addon(tmp_path, {"security/pay_permissions.xml": text})]
    )


# (b) Errors name path:line ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "needle", "message"),
    [
        (
            REFUND.replace("'assigned', 'all'", "'assigned', 'sometimes'"),
            "levels",
            "unknown level 'sometimes'",
        ),
        (
            REFUND.replace("pay_refund", "manage_source"),
            "pay_permission_refund",
            "duplicate permission 'manage_source'",
        ),
        (
            REFUND.replace('    <field name="group" ref="pay_group"/>\n', ""),
            "pay_permission_refund",
            "needs a heading",
        ),
        (
            REFUND.replace('ref="pay_group"', 'ref="nowhere"'),
            "pay_permission_refund",
            "'nowhere' is not declared",
        ),
    ],
    ids=["unknown level", "duplicate key", "no heading", "unknown heading"],
)
def test_a_bad_permission_file_names_its_path_and_line(tmp_path, body, needle, message):
    text = permissions_file(body)
    with pytest.raises(ImproperlyConfigured) as error:
        read_addon(tmp_path, text)
    assert str(error.value).startswith(f"pay/security/pay_permissions.xml:{line_of(text, needle)}:")
    assert message in str(error.value)


def data_file(role: str) -> str:
    return f"""<odoo>
  <data noupdate="1">
    <record id="pay_rolecapability_x" model="accounts.RoleCapability">
      <field name="role" ref="{role}"/>
      <field name="capability">pay_refund</field>
      <field name="level">all</field>
    </record>
  </data>
</odoo>
"""


@pytest.mark.django_db
def test_a_default_level_for_an_unknown_role_names_its_path_and_line(tmp_path, settings):
    text = data_file("no_such_role")
    module = addon(
        tmp_path,
        {"security/pay_permissions.xml": permissions_file(REFUND), "data/pay_data.xml": text},
    )
    settings.SHISO_MODULES = [*settings.SHISO_MODULES, module]
    with pytest.raises(ImproperlyConfigured) as error:
        load_data()
    assert str(error.value).startswith(f"pay/data/pay_data.xml:{line_of(text, 'no_such_role')}:")
    assert "no_such_role" in str(error.value)


def role_data() -> str:
    levels = {
        "administrator": "all",
        "developer": "assigned",
        "operations": "none",
        "functional_consultant": "none",
    }
    rows = "\n".join(
        f"""    <record id="pay_rolecapability_{role}" model="accounts.RoleCapability">
      <field name="role" ref="base.accounts_role_{role}"/>
      <field name="capability">pay_refund</field>
      <field name="level">{level}</field>
    </record>"""
        for role, level in levels.items()
    )
    return f'<odoo>\n  <data noupdate="1">\n{rows}\n  </data>\n</odoo>\n'


@pytest.mark.django_db
def test_an_add_on_permission_is_on_the_role_form_and_gets_its_default_levels(tmp_path, settings):
    module = addon(
        tmp_path,
        {
            "security/pay_permissions.xml": permissions_file(REFUND),
            "data/pay_data.xml": role_data(),
        },
    )
    settings.SHISO_MODULES = [*settings.SHISO_MODULES, module]

    assert level_sets.LEVELS["pay_refund"] == {"none", "assigned", "all"}
    assert level_sets.GROUP_OF["pay_refund"] == "Payments"
    assert list(level_sets.GROUPS)[-1] == "Payments"  # the heading's sequence puts it last
    assert level_sets.choices("pay_refund") == [
        ("none", "None"),
        ("assigned", "Assigned only"),
        ("all", "All"),
    ]
    form = xml_views.build(settings.SHISO_MODULES).models["accounts.Role"].form
    assert (
        form_inputs(form)[("Payments", "pay_refund")] == level_sets.CAPABILITY_LABELS["pay_refund"]
    )
    assert form_inputs(form) == {
        (group, key): label
        for group, caps in level_sets.SHOWN_GROUPS.items()
        for key, label in caps.items()
    }

    load_data()
    got = dict(
        RoleCapability.objects.filter(capability="pay_refund").values_list("role__key", "level")
    )
    assert got == {
        "administrator": "all",
        "developer": "assigned",
        "operations": "none",
        "functional_consultant": "none",
    }
    person = make_admin()
    row = next(
        r for r in person_permissions.permissions_of(person) if r["capability"] == "pay_refund"
    )
    assert row["group"] == "Payments"
    assert [c["value"] for c in row["choices"]] == ["same", "none", "assigned", "all"]
