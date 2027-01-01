"""What a module changes in other modules, worked out from its files (MOD6 part 0, 0160 C3)."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings

from base.modules.changes import Change, module_changes
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401

FILES = {
    "extensions.py": """
from base.inheritance import Extends, computed


class EnvironmentNotes(Extends):
    _inherit = "tenancy.Environment"

    @computed(schema={"type": "string"})
    def nickname(cls, records, request):
        return {}

    def save(self, *args, **kwargs):
        return super().save(*args, **kwargs)

    def _helper(self):
        return None
""",
    "controllers/__init__.py": "",
    "controllers/signin.py": """
from base.controllers.accounts import SignIn
from base.http import route


class MySignIn(SignIn):
    @route()
    def login(self, request):
        return super().login(request)
""",
    "views/example_views.xml": """<odoo>
  <record id="environment_form_more" model="ir.ui.view">
    <field name="name">environments.form.more</field>
    <field name="inherit_id" ref="base.tenancy_environment_view_form"/>
    <field name="arch" type="xml">
      <data>
        <xpath expr="//field[@name='name']" position="after">
          <field name="kind" string="Type again"/>
        </xpath>
      </data>
    </field>
  </record>
</odoo>""",
    "security/example_security.xml": """<odoo>
  <record id="example_client_rule" model="ir.rule">
    <field name="name">Clients: example</field>
    <field name="model_id" ref="base.model_tenancy_client"/>
    <field name="domain_force">[(1, '=', 1)]</field>
    <field name="groups">administrator</field>
  </record>
</odoo>""",
    "security/example_permissions.xml": """<odoo>
  <record id="example_permission" model="shiso.permission">
    <field name="key">example_power</field>
    <field name="name">Use the example power</field>
    <field name="group" ref="base.shiso_permission_group_projects"/>
    <field name="levels" eval="['all']"/>
  </record>
</odoo>""",
    "security/ir.model.access.csv": (
        "id,name,model_id:id,permission,level,perm_read,perm_write,perm_create,perm_unlink\n"
        "access_example_env,Environments: example,base.model_tenancy_environment,"
        "administrator,,1,1,0,0\n"
    ),
}


def add_on(tmp_path: Path, files: dict[str, str] | None = None) -> SimpleNamespace:
    folder = tmp_path / "example"
    files = FILES if files is None else files
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    data = [rel for rel in files if rel.startswith(("views/", "security/"))]
    manifest = {"name": "example", "depends": ["base"], "data": data}
    return SimpleNamespace(name="example", path=folder, manifest=manifest, apps=())


def of(changes: list[Change], kind: str) -> list[Change]:
    return [c for c in changes if c.kind == kind]


def core(name: str) -> list[Change]:
    return module_changes(next(m for m in settings.SHISO_MODULES if m.name == name))


# (a) an add-on that extends, inherits, signs in and adds a rule ---------------------------------


def test_each_change_of_an_add_on_is_listed(tmp_path):
    changes = module_changes(add_on(tmp_path))
    (fields,) = of(changes, "model_fields")
    assert (fields.target, fields.detail) == ("tenancy.Environment", ("nickname",))
    assert "adds 1 field to Environments" in fields.text
    (methods,) = of(changes, "model_methods")
    assert (methods.target, methods.detail) == ("tenancy.Environment", ("save",))  # not _helper
    (view,) = of(changes, "view")
    assert view.target == "base.tenancy_environment_view_form"
    assert view.text == "changes the Environment form"
    assert view.detail == ("after //field[@name='name']",)
    (sign_in,) = of(changes, "sign_in")
    assert sign_in.target == "SignIn" and "accounts/login/" in sign_in.text


def test_security_changes_are_flagged_and_nothing_else_is(tmp_path):
    changes = module_changes(add_on(tmp_path))
    flagged = {(c.kind, c.target) for c in changes if c.security}
    assert flagged == {
        ("sign_in", "SignIn"),
        ("record_rule", "tenancy.Client"),
        ("access", "tenancy.Environment"),
        ("permission", "example_power"),
    }
    (rule,) = of(changes, "record_rule")
    assert rule.text == "changes who can see Clients (1 record rule)"
    assert not any(c.security for c in changes if c.kind in ("model_fields", "view"))


BUILT = {  # what `web/scripts/browser-changes.mjs` writes into web/dist/browser-changes.json
    "example": {
        "registrations": {"fields": ["badge"], "view_widgets": ["gauge"], "systray": ["clock"]},
        "patches": ["FormView", "signIn", None],
    }
}


def with_assets(tmp_path: Path, settings, built: dict[str, Any] | None) -> SimpleNamespace:
    extra = add_on(tmp_path, {})
    extra.manifest["assets"] = {"web.assets_backend": ["example/static/src/**/*"]}
    if built is not None:
        (tmp_path / "browser-changes.json").write_text(json.dumps(built), encoding="utf-8")
        settings.SHISO_BROWSER_CHANGES_FILE = str(tmp_path / "browser-changes.json")
    return extra


def test_browser_changes_are_read_from_the_build(tmp_path, settings):
    changes = module_changes(with_assets(tmp_path, settings, BUILT))
    assert {c.text for c in of(changes, "browser_widget")} == {
        "adds the field widget `badge`",
        "adds the view widget `gauge`",
        "adds `clock` to the `systray` registry",
    }
    patches = of(changes, "browser_patch")
    assert {c.text for c in patches} == {
        "changes the browser code of `FormView`",
        "changes the browser code of `signIn`",
        "changes the browser code of an object that is not detectable",
    }
    assert {c.target for c in patches if c.security} == {"signIn"}
    assert not any("not detectable yet" in c.text for c in changes)


def test_without_a_build_one_line_says_so(tmp_path, settings):
    (line,) = module_changes(with_assets(tmp_path, settings, None))
    assert line.kind == "browser_unknown" and "known after the next web build" in line.text
    settings.SHISO_BROWSER_CHANGES_FILE = str(tmp_path / "missing.json")
    (line,) = module_changes(with_assets(tmp_path, settings, None))
    assert line.kind == "browser_unknown"


def test_a_module_without_assets_lists_no_browser_change(tmp_path):
    assert module_changes(add_on(tmp_path, {})) == []


def test_overriding_a_method_of_an_accounts_model_is_a_security_change(tmp_path):
    files = {
        "extensions.py": """
from base.inheritance import Extends


class RoleMore(Extends):
    _inherit = "accounts.Role"

    def save(self, *args, **kwargs):
        return super().save(*args, **kwargs)


class ClientMore(Extends):
    _inherit = "tenancy.Client"

    def save(self, *args, **kwargs):
        return super().save(*args, **kwargs)
"""
    }
    changes = of(module_changes(add_on(tmp_path, files)), "model_methods")
    assert {(c.target, c.security) for c in changes} == {
        ("accounts.Role", True),
        ("tenancy.Client", False),
    }


# (b) the core modules --------------------------------------------------------------------------


def test_discovery_lists_what_it_adds_to_environment_and_host():
    fields = {c.target: set(c.detail) for c in of(core("discovery"), "model_fields")}
    assert {"observation", "summary", "sharing_resources"} <= fields["tenancy.Environment"]
    assert fields["agents.Host"] == {"sole_client", "client_count", "scanned"}
    methods = {c.target: c.detail for c in of(core("discovery"), "model_methods")}
    assert "tenancy.Client" not in methods  # its rows on Attention say what counts (`shell.py`)
    assert methods["agents.Host"] == ("shape",)
    assert methods["operations.Operation"] == (
        "audit_targets",
        "retention_holds",
        "with_own_period",
        "delete_children",
    )


def test_fleet_overrides_no_method_and_adds_what_an_operation_allows():
    # restart, start and stop are record actions of an environment, which is listed as a method
    changed = [(c.target, c.detail) for c in of(core("fleet"), "model_methods")]
    assert changed == [("tenancy.Environment", ("record_actions",))]
    assert {"can_revise", "can_cancel"} <= set(
        next(
            c.detail
            for c in of(core("fleet"), "model_fields")
            if c.target == "operations.Operation"
        )
    )


def test_core_add_ons_add_their_permissions_and_one_right_to_read_projects():
    secure = [c for c in core("discovery") + core("fleet") if c.security]
    assert {(c.kind, c.target) for c in secure} == {
        ("permission", "discover_hosts"),
        ("permission", "adopt_inventory"),
        ("permission", "add_servers"),
        ("permission", "manage_servers"),
        ("permission", "view_logs"),
        ("records", "accounts.RoleCapability"),  # what the ready-made roles may do with them
        ("access", "tenancy.Project"),  # whoever may adopt a database reads the projects
    }


def test_base_adds_its_computed_field_and_its_permissions():
    changes = core("base")
    (fields,) = of(changes, "model_fields")
    assert (fields.target, fields.detail) == ("tenancy.Client", ("attention_count",))
    assert {c.target for c in of(changes, "permission")} >= {"view_inventory", "configure_access"}
    # discover_hosts moved to fleet
    assert "discover_hosts" not in {c.target for c in of(changes, "permission")}


# (c) a module that changes nothing ---------------------------------------------------------------


def test_a_module_that_changes_nothing_shows_an_empty_list(tmp_path):
    assert module_changes(add_on(tmp_path, {})) == []


# on the Modules form ----------


@pytest.mark.django_db
def test_the_detail_shows_changes_and_security_changes_apart(users):  # noqa: F811
    from base.modules.models import Module

    row = Module.objects.get(name="discovery")
    detail = api_as(users["admin"]).get(f"/api/v1/models/modules.module/{row.pk}").json()
    rows = [row["change"] for row in detail["changes"]]
    assert any(row.startswith("adds 3 fields to Servers") for row in rows)  # one row per change
    assert [row["change"] for row in detail["security_changes"]] == [
        "changes who can use Projects (1 access row)",
        "changes Role permissions (4 records)",
        "Adopt databases",
    ]
    base = Module.objects.get(name="base")
    detail = api_as(users["admin"]).get(f"/api/v1/models/modules.module/{base.pk}").json()
    assert all(r.get("group") for r in detail["security_changes"])


@pytest.mark.django_db
def test_the_form_shows_the_changes_as_a_read_only_line_table(users):  # noqa: F811
    view = api_as(users["admin"]).get("/api/v1/views/modules.Module").json()
    nodes = {n["key"]: n for g in view["form"]["children"] for n in g.get("children", [])}
    assert nodes["changes"]["widget"] == "line_table" and "input" not in nodes["changes"]
    assert [c["name"] for c in nodes["changes"]["columns"]] == ["change"]
    assert nodes["security_changes"]["widget"] == "permission_chips"


def test_a_controller_that_extends_no_one_is_not_a_change():
    assert of(core("discovery"), "controller") == []
