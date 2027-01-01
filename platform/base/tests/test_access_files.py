"""Access CSV, record rules and data files (MOD2 part 1b, decision 0161 points 9 to 13 and 21).

(a) the tenancy models give the same answers as before the files existed;
(b) the access CSV is checked at start; (c) record rules; (d) data files and external IDs;
(e) the load step. Add-ons in (b) to (e) are small module folders in tmp_path.
"""

import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command

from base.accounts.authority import AuthorityContext
from base.accounts.models import ExternalId, Role, RoleCapability
from base.tests.access_snapshot import (
    ACCESS_FILE,
    ROLES_FILE,
    access_snapshot,
    people,
    roles_snapshot,
)
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.tenancy_snapshot import dump
from base.tracking import track
from base.view_engine import access, data_files

pytestmark = pytest.mark.django_db
WRITE = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))

HEADER = "id,name,model_id:id,permission,level,perm_read,perm_write,perm_create,perm_unlink"


def base_module() -> Any:
    return next(m for m in settings.SHISO_MODULES if m.name == "base")


def addon(tmp_path: Path, name: str, files: dict[str, str]) -> Any:
    folder = tmp_path / name
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    manifest = {"name": name, "depends": ["base"], "data": list(files)}
    return SimpleNamespace(name=name, path=folder, manifest=manifest, apps=())


def at(text: str, marker: str) -> int:
    return next(i for i, t in enumerate(text.splitlines(), 1) if marker in t)


def rule_file(
    model_id: str = "base.model_tenancy_client", domain: str = "[('slug', '=', 'a')]"
) -> str:
    return f"""<odoo>
  <record id="tenancy_client_rule_narrow" model="ir.rule">
    <field name="name">Narrow</field>
    <field name="model_id" ref="{model_id}"/>
    <field name="domain_force">{domain}</field>
  </record>
</odoo>
"""


# (a) Same access --------------------------------------------------------------------------------


def test_tenancy_access_equals_the_snapshot_taken_before_the_files(world):  # noqa: F811
    taken = access_snapshot(world)
    if WRITE:
        ACCESS_FILE.write_text(dump(taken), encoding="utf-8")
    assert dump(taken) == ACCESS_FILE.read_text(encoding="utf-8")


def test_the_tenancy_answers_come_from_the_files():
    built = access.load()
    assert {"tenancy.Client", "tenancy.Project", "tenancy.Environment"} <= set(built.rows)


# (b) The access CSV ---------------------------------------------------------------------------

CSV_ROW = "r1,Row,base.model_tenancy_client,,,1,0,0,0"
CSV_ERRORS = {
    "unknown column": (HEADER + ",extra", 1),
    "unknown model": (f"{HEADER}\nr1,Row,base.model_tenancy_nothing,,,1,0,0,0", 2),
    "unknown permission": (
        f"{HEADER}\nr1,Row,base.model_tenancy_client,fly_to_moon,all,1,0,0,0",
        2,
    ),
    "level without permission": (f"{HEADER}\nr1,Row,base.model_tenancy_client,,all,1,0,0,0", 2),
    "level with administrator": (
        f"{HEADER}\nr1,Row,base.model_tenancy_client,administrator,all,1,0,0,0",
        2,
    ),
    "permission without level": (
        f"{HEADER}\nr1,Row,base.model_tenancy_client,view_inventory,,1,0,0,0",
        2,
    ),
    "level the permission does not take": (
        f"{HEADER}\nr1,Row,base.model_tenancy_client,view_inventory,sanitized,1,0,0,0",
        2,
    ),
    "bad flag": (f"{HEADER}\nr1,Row,base.model_tenancy_client,,,yes,0,0,0", 2),
    "duplicate row id": (f"{HEADER}\n{CSV_ROW}\n{CSV_ROW}", 3),
}


@pytest.mark.parametrize("case", CSV_ERRORS)
def test_the_access_csv_is_refused_at_start_naming_path_and_line(tmp_path, case):
    text, line = CSV_ERRORS[case]
    module = addon(tmp_path, "bad", {"security/ir.model.access.csv": text})
    with pytest.raises(ImproperlyConfigured) as caught:
        access.build([base_module(), module])
    assert f"bad/security/ir.model.access.csv:{line}" in str(caught.value).replace("\\", "/")


def test_rows_say_who_may_do_what_and_a_model_without_a_row_gives_no_access(tmp_path, world):  # noqa: F811
    text = f"""{HEADER}
r1,Everyone reads,base.model_tenancy_project,,,1,0,0,0
r2,Admin writes,base.model_tenancy_project,administrator,,1,1,1,1
r3,Permission,base.model_tenancy_environment,view_inventory,assigned,1,0,0,0
"""
    built = access.build([addon(tmp_path, "t", {"security/ir.model.access.csv": text})])
    ctx = {name: AuthorityContext.for_user(user) for name, user in people(world).items()}
    assert built.refusal("tenancy.Project", "read", ctx["nobody"]) is None
    assert built.refusal("tenancy.Project", "write", ctx["developer"])
    assert built.refusal("tenancy.Project", "write", ctx["administrator"]) is None
    # a minimum level: the developer holds view_inventory at assigned, nobody holds it
    assert built.refusal("tenancy.Environment", "read", ctx["developer"]) is None
    assert built.refusal("tenancy.Environment", "read", ctx["nobody"])
    assert built.refusal("tenancy.Environment", "create", ctx["administrator"])  # no flag
    for op in ("read", "write", "create", "unlink"):  # no row at all: nobody, administrator too
        assert built.refusal("tenancy.Client", op, ctx["administrator"])


def test_a_governed_model_with_no_row_answers_403_over_http(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(access, "load", lambda: access.build([]))
    api = api_as(make_admin("norow"))
    assert api.get("/api/v1/models/tenancy.client/").status_code == 403
    assert api.post("/api/v1/models/tenancy.client/", {}, format="json").status_code == 403


def test_model_ids_are_made_for_every_model_without_rows_in_the_database():
    from base.view_engine.access import model_ids

    ids = model_ids()
    assert ids["base.model_tenancy_client"] == "tenancy.Client"
    assert ids["base.model_accounts_apitoken"] == "accounts.ApiToken"
    assert ids["fleet.model_agents_host"] == "agents.Host"
    every = {
        f"{m._meta.app_label}.{m.__name__}"
        for m in django_apps.get_app_config("tenancy").get_models()
    }
    assert every <= set(ids.values())
    assert not ExternalId.objects.filter(name__startswith="model_").exists()  # computed, not stored


def test_the_plain_app_model_form_is_refused_naming_path_and_line(tmp_path):
    text = HEADER + "\nr1,Row,tenancy.Client,,,1,0,0,0"
    module = addon(tmp_path, "bad", {"security/ir.model.access.csv": text})
    with pytest.raises(ImproperlyConfigured) as caught:
        access.build([base_module(), module])
    message = str(caught.value).replace("\\", "/")
    assert "bad/security/ir.model.access.csv:2" in message and "model_tenancy_client" in message


def test_the_tenancy_csv_names_models_by_external_id():
    text = (Path(settings.BASE_DIR) / "base/tenancy/security/ir.model.access.csv").read_text(
        encoding="utf-8"
    )
    assert "base.model_tenancy_client" in text and ",tenancy." not in text


# (c) Record rules ----------------------------------------------------------------------------

RULE_ERRORS = {
    "unknown model": (rule_file(model_id="base.model_tenancy_nothing"), "model_tenancy_nothing"),
    "unknown field": (rule_file().replace('name="name"', 'name="nom"'), 'name="nom"'),
}


@pytest.mark.parametrize("case", RULE_ERRORS)
def test_a_bad_rule_record_stops_start_naming_path_and_line(tmp_path, case):
    text, marker = RULE_ERRORS[case]
    module = addon(tmp_path, "bad", {"security/rule.xml": text})
    with pytest.raises(ImproperlyConfigured) as caught:
        access.build([base_module(), module])
    assert f"bad/security/rule.xml:{at(text, marker)}" in str(caught.value).replace("\\", "/")


def test_the_tenancy_rules_come_from_rule_records_in_the_base_module():
    built = access.load()
    assert [r.id for r in built.rules["tenancy.Client"]] == [
        "tenancy_client_rule_user",
        "tenancy_client_rule_administrator",
    ]
    assert {"tenancy.Project", "tenancy.Environment"} <= set(built.rules)


def test_an_add_on_rule_narrows_what_the_base_rule_shows(tmp_path, world, monkeypatch):  # noqa: F811
    module = addon(tmp_path, "narrow", {"security/rule.xml": rule_file()})
    built = access.build([base_module(), module])
    admin = make_admin("narrow-admin")
    ctx = AuthorityContext.for_user(admin)
    plain = access.build([base_module()]).scoped("tenancy.Client", ctx)
    assert {c.slug for c in plain} == {"a", "b"}
    assert {c.slug for c in built.scoped("tenancy.Client", ctx)} == {"a"}  # AND, not OR
    monkeypatch.setattr(access, "load", lambda: built)
    rows = api_as(admin).get("/api/v1/models/tenancy.client/").json()["results"]
    assert {r["slug"] for r in rows} == {"a"}


# (d) Data files -------------------------------------------------------------------------------

ROLE = """<odoo>
  <data noupdate="{noupdate}">
    <record id="role_auditor" model="accounts.Role">
      <field name="key">auditor</field>
      <field name="name">Auditor</field>
    </record>
  </data>
</odoo>
"""


def reload(*modules: Any) -> None:
    data_files.load_data([base_module(), *modules])


def test_the_seeded_roles_have_external_ids_and_equal_the_snapshot_taken_first():
    taken = roles_snapshot()
    if WRITE:
        ROLES_FILE.write_text(dump(taken), encoding="utf-8")
    assert taken == json.loads(ROLES_FILE.read_text(encoding="utf-8"))
    ids = ExternalId.objects.filter(module="base")
    assert ids.filter(model="accounts.Role").count() == 4
    assert (
        ids.filter(model="accounts.RoleCapability").count() == 68
    )  # discovery and fleet own 16, monitoring 8, mail 4
    assert ExternalId.objects.filter(model="accounts.RoleCapability").count() == 100
    assert ExternalId.objects.get(module="base", name="accounts_role_administrator").res_id == (
        str(Role.objects.get(key="administrator").pk)
    )


def test_the_old_seed_migrations_are_emptied_but_kept():
    RoleCapability.objects.all().delete()
    Role.objects.all().delete()
    for name in ("0004_seed_roles", "0007_discovery_capabilities", "0011_add_servers_capability"):
        importlib.import_module(f"base.accounts.migrations.{name}").seed(django_apps, None)
    assert not Role.objects.exists() and not RoleCapability.objects.exists()


def test_a_database_that_has_the_rows_gets_external_ids_by_natural_key_and_no_copies():
    before = roles_snapshot()
    pks = dict(Role.objects.values_list("key", "pk"))
    ExternalId.objects.all().delete()  # what a database seeded by the old migrations looks like
    reload()
    assert roles_snapshot() == before
    assert dict(Role.objects.values_list("key", "pk")) == pks
    assert RoleCapability.objects.count() == 100
    assert ExternalId.objects.filter(module="base", model="accounts.RoleCapability").count() == 68


def test_noupdate_records_survive_a_second_load_and_the_others_are_rewritten():
    level = RoleCapability.objects.get(role__key="developer", capability="view_inventory")
    level.level = "all"
    level.save()
    developer = Role.objects.get(key="developer")
    developer.name = "Renamed by hand"
    developer.save()
    track(developer, None)
    reload()
    level.refresh_from_db()
    developer.refresh_from_db()
    assert level.level == "all"  # noupdate="1": an administrator's edit stays
    assert developer.name == "Developer"  # no noupdate: rewritten from the file


def test_an_add_on_record_follows_its_noupdate_flag(tmp_path):
    for flag, kept in (("1", "Edited"), ("0", "Auditor")):
        Role.objects.filter(key="auditor").delete()
        ExternalId.objects.filter(module="aud").delete()
        module = addon(tmp_path / flag, "aud", {"data/roles.xml": ROLE.format(noupdate=flag)})
        reload(module)
        Role.objects.filter(key="auditor").update(name="Edited")
        reload(module)
        assert Role.objects.get(key="auditor").name == kept
        assert ExternalId.objects.get(module="aud", name="role_auditor").noupdate == (flag == "1")


DATA_ERRORS = {
    "ref to a missing id": (
        """<odoo>
  <record id="cap" model="accounts.RoleCapability">
    <field name="role" ref="nothing"/>
    <field name="capability">view_logs</field>
    <field name="level">all</field>
  </record>
</odoo>
""",
        "ref=",
    ),
    "unknown model": ('<odoo><record id="x" model="accounts.Nothing"/></odoo>', "<record"),
    "unknown field": (
        '<odoo><record id="x" model="accounts.Role"><field name="nope">1</field></record></odoo>',
        "<field",
    ),
    "setting default that is not a number": (
        '<odoo><record id="x" model="configuration.Setting"><field name="key">a.b</field>'
        '<field name="label">A</field><field name="type">int</field>'
        '<field name="default">many</field><field name="help">Counts.</field></record></odoo>',
        "<record",
    ),
    "setting minimum above its maximum": (
        '<odoo><record id="x" model="configuration.Setting"><field name="key">a.b</field>'
        '<field name="label">A</field><field name="type">int</field>'
        '<field name="default">7</field><field name="minimum">9</field>'
        '<field name="maximum">5</field><field name="help">Counts.</field></record></odoo>',
        "<record",
    ),
    "eval that is not a literal": (
        '<odoo><record id="x" model="accounts.Role">'
        '<field name="key" eval="__import__(\'os\').name"/></record></odoo>',
        "<field",
    ),
}


@pytest.mark.parametrize("case", DATA_ERRORS)
def test_a_bad_data_record_stops_the_load_naming_path_and_line(tmp_path, case):
    text, marker = DATA_ERRORS[case]
    module = addon(tmp_path, "bad", {"data/bad.xml": text})
    with pytest.raises(ImproperlyConfigured) as caught:
        reload(module)
    assert f"bad/data/bad.xml:{at(text, marker)}" in str(caught.value).replace("\\", "/")
    assert not Role.objects.filter(key="x").exists()


# (e) The load step ----------------------------------------------------------------------------


def test_data_loads_right_after_migrate_and_not_when_the_app_starts(monkeypatch):
    RoleCapability.objects.all().delete()
    Role.objects.all().delete()
    ExternalId.objects.all().delete()
    calls: list[int] = []
    real = data_files.load_data

    def counted(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        real(*args, **kwargs)

    monkeypatch.setattr(data_files, "load_data", counted)
    django_apps.get_app_config("view_engine").ready()  # an app start
    assert not calls and not Role.objects.exists()
    call_command("migrate", verbosity=0)  # post_migrate
    assert calls and Role.objects.count() == 4 and RoleCapability.objects.count() == 100
