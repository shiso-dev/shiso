"""The tab Settings of a client, a project, an environment and a server: which fields the form
draws there, for whom, and what SHISO refuses at start."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from django.urls import get_resolver

from base.accounts import services as accounts
from base.accounts.models import Grant, Role, RoleCapability, User
from base.configuration import declarations, section_api, services
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
    require_mfa_for,
)
from base.view_engine import checks, xml_views
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db

UPLOAD, BEFORE = "backup.upload_limit", "backup.enterprise_notice_days"
SIZE, TIMEOUT = "source.largest_repository_gb", "source.longest_fetch_minutes"
MODULES = "deploy.modules"
FORMS = {
    "tenancy.Client": [UPLOAD, BEFORE],
    "tenancy.Project": [UPLOAD, SIZE, TIMEOUT, MODULES],
    "tenancy.Environment": [UPLOAD],
    "agents.Host": [UPLOAD],
}
SERVER_FIRST = "A server's own value counts first."


def field(key: str) -> str:
    return key.replace(".", "__")


@pytest.fixture(autouse=True)
def _fresh():
    forget()
    xml_views.clear()
    yield
    forget()
    xml_views.clear()


@pytest.fixture
def admin() -> User:
    return make_admin("tab-admin")


def walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("children") or ():
        yield from walk(child)


def views(user: User, model: str) -> Any:
    return api_as(user).get(f"/api/v1/views/{model}")


def the_tab(form: dict[str, Any], model: str) -> dict[str, Any]:
    found = [n for n in walk(form) if n.get("type") == "tab" and n["key"] == "settings"]
    assert len(found) == 1, f"{model} has {len(found)} tabs Settings"
    return found[0]


def tab_of(user: User, model: str) -> dict[str, Any]:
    answer = views(user, model)
    assert answer.status_code == 200, answer.content
    return the_tab(answer.json()["form"], model)


def fields_of(node: dict[str, Any]) -> list[str]:
    return [n["field"] for n in walk(node) if n.get("field")]


def headings(node: dict[str, Any]) -> list[str]:
    return [n["label"] for n in walk(node) if n.get("type") == "group" and n.get("label")]


def node_of(tab: dict[str, Any], key: str) -> dict[str, Any]:
    found = [n for n in walk(tab) if n.get("field") == field(key)]
    assert len(found) == 1, f"{key} is drawn {len(found)} times"
    return found[0]


# ---- What the real modules get ---------------------------------------------------------------


@pytest.mark.parametrize("model", FORMS)
def test_each_record_form_ends_in_a_tab_with_every_setting_of_its_level(admin, model):
    tab = tab_of(admin, model)
    assert tab["label"] == "Settings"
    assert fields_of(tab) == [field(key) for key in FORMS[model]]  # subject, sequence, key
    form = views(admin, model).json()["form"]
    tabs = [n["key"] for n in walk(form) if n.get("type") == "tab"]
    assert tabs[-1] == "settings", tabs


@pytest.mark.parametrize("model", FORMS)
def test_a_heading_is_the_name_of_the_page_in_settings_in_the_menu_order(admin, model):
    tree = api_as(admin).get("/api/v1/navigation?version=2").json()
    pages = [
        item["label"]
        for app in tree["apps"]
        if app["key"] == "base.menu_settings"
        for item in app["items"]
        if item["label"] in ("Backups", "Code", "Deployments")
    ]
    wanted = ["Backups", "Code", "Deployments"] if model == "tenancy.Project" else ["Backups"]
    tab = tab_of(admin, model)
    top = [n["label"] for n in tab["children"]]
    assert top == [page for page in pages if page in wanted]
    for n in walk(tab):  # no heading says again what a field below it says
        if n.get("type") == "group":
            assert n["label"] not in [f.get("label") for f in walk(n) if f.get("field")]


def test_a_small_heading_stands_only_where_a_subject_has_two_of_them(admin):
    project = tab_of(admin, "tenancy.Project")
    assert headings(project) == ["Backups", "Code", "Repositories", "Fetching", "Deployments"]
    assert headings(tab_of(admin, "tenancy.Client")) == ["Backups", "Storage", "Subscription"]
    assert headings(tab_of(admin, "agents.Host")) == ["Backups"]


@pytest.mark.parametrize("model", FORMS)
def test_each_field_is_drawn_from_what_the_page_in_settings_says_of_it(admin, model):
    tab = tab_of(admin, model)
    for key in FORMS[model]:
        setting = Setting.objects.get(key=key)
        said = section_api.shown_field(setting, "")
        node = node_of(tab, key)
        assert node["label"] == said["label"]
        assert said["value_input"].items() <= node["input"].items()
        for part in ("default", "default_text", "minimum", "maximum", "warning"):
            assert node["setting"][part] == said[part], (key, part)
        also_on_servers = "server" in setting.levels and model in (
            "tenancy.Client",
            "tenancy.Project",
        )
        assert node["help"] == (
            f"{setting.help} {SERVER_FIRST}" if also_on_servers else setting.help
        )


def test_the_views_pass_the_checks_at_start_with_the_long_help_of_a_setting(admin):
    assert len(Setting.objects.get(key=UPLOAD).help) > checks.MAX_HELP
    tab_of(admin, "tenancy.Client")  # it is really drawn
    assert checks.check_views() == []


@pytest.mark.parametrize("model", ["tenancy.Project", "tenancy.Environment"])
def test_whoever_differs_is_named_with_the_record_above(admin, model):
    client = Client.objects.create(name="Parent Client", slug="parent")
    project = Project.objects.create(client=client, name="Parent Project")
    record: Any = project
    above = client.name
    if model == "tenancy.Environment":
        record = Environment.objects.create(
            project=project, client=client, name="Production", kind="production"
        )
        above = project.name
    services.change_own(admin, Setting.objects.get(key=UPLOAD), record, "500")
    answer = api_as(admin).get("/api/v1/settings/backups").json()
    (row,) = answer["different_for"]
    assert row.get("parent") == above


def test_a_value_outside_a_narrowed_hard_range_does_not_stop_saving_the_name(admin):
    """Guard: holds today and must go on holding with the fields in the form."""
    project = Project.objects.create(client=Client.objects.create(name="N", slug="n"), name="P")
    services.change_own(admin, Setting.objects.get(key=SIZE), project, "900")
    Setting.objects.filter(key=SIZE).update(ceiling=100)
    forget()
    address = f"/api/v1/models/tenancy.project/{project.pk}"
    assert api_as(admin).get(address).json()[field(SIZE)] == "900"
    answer = api_as(admin).patch(address, {"name": "Renamed"}, format="json")
    assert answer.status_code == 200, answer.content


# ---- Who sees the tab ------------------------------------------------------------------------


def granted(name: str, role: str, client: Client) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client=client)
    return user


RECORDS_ABOVE = {"tenancy.Client", "tenancy.Project", "tenancy.Environment"}


def of_no_administrator(user: User, opens: set[str] = RECORDS_ABOVE) -> None:
    """`opens`: the models whose views this person is given at all."""
    for model in FORMS:
        answer = views(user, model)
        assert answer.status_code == (200 if model in opens else 404), (model, answer.status_code)
        if model not in opens:
            continue
        form = answer.json()["form"]
        assert not [n for n in walk(form) if n.get("key") == "settings"], model
        assert not [
            f for f in fields_of(form) if f.startswith(("backup__", "source__", "deploy__"))
        ], model
        text = answer.content.decode()
        for key in FORMS[model]:
            setting = Setting.objects.get(key=key)
            for trace in (field(key), setting.label, setting.help):
                assert trace not in text, (model, trace)


@pytest.mark.parametrize("role", ["developer", "functional_consultant", "operations"])
def test_somebody_with_a_line_on_the_client_gets_no_tab(admin, role):
    client = Client.objects.create(name="Acme", slug="acme")
    user = granted(f"tab-{role}", role, client)
    for model in FORMS:
        tab_of(admin, model)  # the control
    of_no_administrator(user)


def test_adding_servers_brings_no_tab(admin):
    role = Role.objects.create(key="adders", name="adders")
    for capability in ("add_servers", "discover_hosts"):
        RoleCapability.objects.create(role=role, capability=capability, level="all")
    user = make_user("tab-adder")
    Grant.objects.create(user=user, role=role, client=Client.objects.create(name="A", slug="a"))
    make_host()
    tab_of(admin, "agents.Host")
    of_no_administrator(user, {"agents.Host"})


def test_an_administrator_without_two_step_sign_in_gets_no_tab(admin):
    require_mfa_for("administrator")
    client = Client.objects.create(name="Acme", slug="acme")
    late = make_user_without_two_step("tab-late")
    for role in ("developer", "administrator"):
        Grant.objects.create(
            user=late,
            role=Role.objects.get(key=role),
            client=client if role == "developer" else None,
        )
    for model in FORMS:
        tab_of(admin, model)
    of_no_administrator(late)


def test_a_service_account_and_its_token_get_no_tab(admin):
    from rest_framework.test import APIClient

    account = User.objects.create(
        username="tab-robot", is_service_account=True, service_account_owner=admin
    )
    client = Client.objects.create(name="Acme", slug="acme")
    Grant.objects.create(user=account, role=Role.objects.get(key="developer"), client=client)
    _, raw = accounts.issue_api_token(admin, account)
    api = APIClient(HTTP_AUTHORIZATION=f"Bearer {raw}")
    for model in FORMS:
        tab_of(admin, model)
        answer = api.get(f"/api/v1/views/{model}")
        assert answer.status_code == (200 if model in RECORDS_ABOVE else 404), model
        assert not any(p in answer.content for p in (b"backup__", b"source__", b"deploy__"))


# ---- A module made here ----------------------------------------------------------------------

SETTING = """
<record id="{id}" model="configuration.Setting">
  <field name="key">sample.memory_mb</field>
  <field name="label">Memory (MB)</field>
  <field name="help">How much memory it may use.</field>
  <field name="type">int</field>
  <field name="default">2048</field>
  <field name="section">widgets</field>
  <field name="levels" eval="['client', 'project', 'environment', 'server']"/>
</record>"""

PAGE = """
<record id="gadgets_action" model="ir.actions.client">
  <field name="name">Widgets</field>
  <field name="tag">settings_section</field>
  <field name="path">/settings/widgets</field>
  <field name="context">{'section': 'widgets'}</field>
</record>
<menuitem id="gadgets_menu" name="Widgets" parent="base.menu_settings"
          action="gadgets_action" groups="administrator"/>"""


def view(id: str, ref: str, body: str) -> str:
    return f"""<record id="{id}" model="ir.ui.view">
      <field name="inherit_id" ref="{ref}"/>
      <field name="arch" type="xml"><data>{body}</data></field>
    </record>"""


def gadgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, records: str, depends: tuple[str, ...] = ()
) -> list[Any]:
    """The installed modules and one more, made here, with its settings declared."""
    (tmp_path / "data.xml").write_text(f"<odoo>{records}</odoo>", encoding="utf-8")
    manifest = {"name": "gadgets", "depends": ["base", *depends], "data": ["data.xml"]}
    module = SimpleNamespace(name="gadgets", path=tmp_path, manifest=manifest, apps=())
    modules = [*django_settings.SHISO_MODULES, module]
    xml_views.clear()
    found = declarations.declared(modules)
    monkeypatch.setattr(declarations, "installed", lambda: found)
    return modules


def built(modules: list[Any]) -> Any:
    _ = get_resolver().url_patterns  # importing the URLs registers the model APIs
    return xml_views.build(modules)


def form_tree(made: Any, model: str) -> dict[str, Any]:
    """The built form, its nodes named as the views answer names them."""

    def plain(node: Any) -> dict[str, Any]:
        return {
            "type": type(node).__name__.lower(),
            "key": node.key,
            "label": node.label,
            "field": getattr(node, "field", None),
            "children": [plain(child) for child in getattr(node, "children", ())],
        }

    return plain(made.models[model].form)


def test_one_more_setting_with_levels_needs_no_view_on_any_of_the_four_forms(tmp_path, monkeypatch):
    modules = gadgets(tmp_path, monkeypatch, SETTING.format(id="memory") + PAGE)
    made = built(modules)
    for model in FORMS:
        tab = the_tab(form_tree(made, model), model)
        assert "sample__memory_mb" in fields_of(tab), model
        assert "Widgets" in headings(tab), model


def test_the_tab_may_hold_other_fields_and_stays_behind_a_page_added_later(tmp_path, monkeypatch):
    body = """<xpath expr="//page[@name='settings']" position="inside">
        <group name="restore" string="Restore"><field name="project_count"/></group>
      </xpath>
      <xpath expr="//notebook" position="inside">
        <page name="later" string="Later">
          <field name="environment_count"/>
        </page>
      </xpath>"""
    made = built(gadgets(tmp_path, monkeypatch, view("ext", "base.tenancy_client_view_form", body)))
    form = form_tree(made, "tenancy.Client")
    tab = the_tab(form, "tenancy.Client")
    assert {"project_count", field(UPLOAD), field(BEFORE)} <= set(fields_of(tab))
    tabs = [n["key"] for n in walk(form) if n.get("type") == "tab"]
    assert "later" in tabs and tabs[-1] == "settings"


@pytest.mark.parametrize(
    "body",
    [
        '<xpath expr="//settings" position="replace"/>',
        '<xpath expr="//settings" position="after"><settings/></xpath>',
    ],
    ids=["none", "two"],
)
def test_a_form_without_exactly_one_settings_tag_is_refused_at_start(tmp_path, monkeypatch, body):
    modules = gadgets(tmp_path, monkeypatch, view("ext", "base.tenancy_project_view_form", body))
    with pytest.raises(ImproperlyConfigured) as raised:
        declarations.check_pages(modules)
    said = str(raised.value)
    assert "tenancy.project" in said.lower()
    assert any(key in said for key in FORMS["tenancy.Project"]), said


def test_a_level_without_any_setting_gets_no_tab(tmp_path, monkeypatch):
    records = "".join(
        f"""<record id="less_{n}" model="configuration.Setting">
          <field name="key">{key}</field>
          <field name="levels" eval="{levels}"/>
        </record>"""
        for n, (key, levels) in enumerate(
            [(UPLOAD, "['project', 'environment', 'server']"), (BEFORE, "[]")]
        )
    )
    made = built(gadgets(tmp_path, monkeypatch, records, depends=("backup",)))
    the_tab(form_tree(made, "tenancy.Project"), "tenancy.Project")  # the control
    form = form_tree(made, "tenancy.Client")
    assert not [n for n in walk(form) if n.get("key") == "settings"]
