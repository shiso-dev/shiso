"""Writing a value of its own for a client, a project, an environment or a server, and the values
of one section for everybody: who may do it, what is refused, what the audit log keeps.

The settings are declared here: no module declares one with levels yet. In every attack an
administrator does the same thing with success, so a refusal is never a field that does not exist.
"""

import json
import re
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, transaction

from base.accounts import services as accounts
from base.accounts.models import Grant, Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.configuration import declarations, services, values
from base.configuration.models import Setting, SettingValue
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user, require_mfa_for
from base.tracking import track
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db
KEY, FIELD = "sample.memory_mb", "sample__memory_mb"
KEEP = "sample.keep"
PRODUCTION, STAGING = "sample__keep__production", "sample__keep__staging"
LEVELS = ["environment", "server", "project", "client"]
TYPES = ["production", "staging", "development"]
SECRET = "73214"  # a value nobody but an administrator may meet
SECTION = "/api/v1/settings/sample"
HOSTS = "/api/v1/models/agents.host/"
PLATFORM = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh_cache():
    values.forget()
    yield
    values.forget()


@pytest.fixture
def declare(monkeypatch):
    """Declares a setting as a module's data file does: known at start, and in the database."""
    found: dict[str, Setting] = {}
    monkeypatch.setattr(declarations, "installed", lambda: found, raising=False)

    def one(key: str = KEY, **fields: Any) -> Setting:
        given = {
            "type": "int", "default": "100", "section": "sample", "label": key, "levels": LEVELS,
        }  # fmt: skip
        found[key] = Setting.objects.create(key=key, **{**given, **fields})
        return found[key]

    return one


@pytest.fixture
def servers(monkeypatch):
    """Which server is meant, for each environment id; a module says it by overriding the method."""
    where: dict[int, Any] = {}
    monkeypatch.setattr(
        Environment,
        "setting_servers",
        classmethod(lambda cls: {KEY: lambda environment: where.get(environment.pk)}),
        raising=False,
    )
    return where


def make_env(kind: str = "staging", project: Project | None = None) -> Environment:
    name = uuid.uuid4().hex[:10]
    if project is None:
        client = Client.objects.create(name=f"Client {name}", slug=name)
        project = Project.objects.create(client=client, name=f"Project {name}")
    return Environment.objects.create(project=project, client=project.client, name=name, kind=kind)


def rename(record: Any, name: str) -> None:
    record.name = name
    record.save()
    track(record, None)


def of_each(env: Environment) -> dict[str, Any]:
    return {
        "client": env.client, "project": env.project, "environment": env, "server": make_host(),
    }  # fmt: skip


def address(record: Any) -> str:
    return f"/api/v1/models/{record._meta.label_lower}/{record.pk}"


def save(user: User, record: Any, **body: Any) -> Any:
    return api_as(user).patch(address(record), body, format="json")


def shown(user: User, record: Any) -> dict[str, Any]:
    answer = api_as(user).get(address(record))
    assert answer.status_code == 200, answer.content
    body: dict[str, Any] = answer.json()
    return body


def stored(record: Any, key: str = KEY) -> dict[str, str]:
    """The own values of `record` by environment type."""
    rows = SettingValue.objects.filter(
        setting__key=key, model=record._meta.label, record_id=str(record.pk)
    )
    return dict(rows.values_list("environment_type", "value"))


def events(action: str = "setting.own_changed") -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


@pytest.fixture
def admin() -> User:
    return make_admin("own-values-admin")


@pytest.fixture
def person() -> Any:
    """Makes somebody with rights on one client, or one who may add and read servers."""

    def make(name: str, client: Client | None = None, *capabilities: str) -> User:
        user = make_user(name)
        role = Role.objects.get(key="developer")
        if capabilities:
            role = Role.objects.create(key=name, name=name)
            for capability in capabilities:
                RoleCapability.objects.create(role=role, capability=capability, level="all")
        Grant.objects.create(user=user, role=role, client=client or make_env().client)
        return user

    return make


# ---- Attacks: who sees and who saves ---------------------------------------------------------


def test_attack_01_rights_on_a_client_show_no_own_value_and_no_source(
    declare, servers, admin, person
):
    declare()
    ours, theirs = make_env(), make_env()
    rename(ours.client, "Visible client")
    server = make_host(name="hidden-server")
    servers[ours.pk] = server
    assert save(admin, server, **{FIELD: "8111"}).status_code == 200
    for env in (ours, theirs):
        for record in (env.client, env.project, env):
            assert save(admin, record, **{FIELD: SECRET}).status_code == 200, record
    ann = person("ann", ours.client)
    for record in (ours.client, ours.project, ours):
        assert shown(admin, record)[FIELD] == SECRET  # the control
        text = json.dumps(shown(ann, record))
        for trace in (SECRET, "8111", "sample__", "hidden-server", "inherited_"):
            assert trace not in text, (record, trace)
        base = address(record).rsplit("/", 1)[0] + "/"
        condition = json.dumps([[FIELD, "=", SECRET]])
        for query in ("", f"?search={SECRET}", f"?ordering={FIELD}", f"?{FIELD}={SECRET}",
                      f"?domain={condition}", f"?group_by={FIELD}"):  # fmt: skip
            for who in (ann, admin):  # lists and exports never carry them, for nobody
                found = json.dumps(api_as(who).get(base + query).json())
                assert "hidden-server" not in found and "inherited_" not in found, (record, query)
                assert '"sample__' not in found.replace(FIELD, "") and "8111" not in found
        assert SECRET not in json.dumps(api_as(admin).get(base).json())
        exported = api_as(admin).get(f"/api/v1/exports/{record._meta.label}")
        assert exported.status_code == 200
        rows = b"".join(cast(Any, exported).streaming_content)
        assert record.name.encode() in rows and SECRET.encode() not in rows
    for record in (theirs.client, theirs.project, theirs):
        assert api_as(ann).get(address(record)).status_code == 404


def test_attack_02_the_same_person_cannot_save_one_alone_or_beside_another_field(
    declare, admin, person
):
    declare()
    env = make_env()
    ann = person("ann", env.client)
    for record in (env.client, env.project, env):
        before = record.name
        for body in ({FIELD: "5"}, {FIELD: "5", "name": "Other"}, {FIELD: None}):
            assert save(ann, record, **body).status_code == 403, (record, body)
            record.refresh_from_db()
            assert (record.name, stored(record)) == (before, {})
        assert save(admin, record, **{FIELD: "5"}).status_code == 200
        assert stored(record) == {"": "5"}


def test_attack_03_adding_servers_does_not_include_their_settings(declare, admin, person):
    declare()
    server = make_host(name="Before")
    bob = person("bob", None, "add_servers", "discover_hosts")
    assert save(bob, server, name="Edited").status_code == 200  # the control: he may edit it
    unknown = save(bob, server, sample__nothing="5")
    for body in ({FIELD: "5"}, {FIELD: "5", "name": "Other"}, {FIELD: None}, {FIELD: ""}):
        answer = save(bob, server, **body)
        assert answer.status_code == 400, body
        # the answer for a setting that exists is the answer for one that does not
        assert answer.json() == json.loads(
            json.dumps(unknown.json()).replace("sample__nothing", FIELD)
        )
        server.refresh_from_db()
        assert (server.name, stored(server)) == ("Edited", {})
    assert "sample__" not in json.dumps(shown(bob, server))
    count = Host.objects.count()
    answers = [
        api_as(bob).post(HOSTS, {"name": "new", name: "5"}, format="json")
        for name in (FIELD, "sample__nothing")
    ]
    assert [a.status_code for a in answers] == [400, 400]
    assert answers[0].content.replace(FIELD.encode(), b"") == answers[1].content.replace(
        b"sample__nothing", b""
    )
    assert Host.objects.count() == count and not SettingValue.objects.exists()
    assert api_as(bob).post(HOSTS, {"name": "new"}, format="json").status_code == 201
    assert save(admin, server, **{FIELD: "5"}).status_code == 200
    assert stored(server) == {"": "5"}


def test_attack_04_the_body_cannot_name_another_record_level_or_setting(declare, admin):
    setting = declare()
    env, other = make_env(), make_env()
    for extra in (
        {"id": other.pk}, {"pk": other.pk}, {"record_id": str(other.pk)}, {"model": "agents.Host"},
        {"level": "client"}, {"setting": setting.pk}, {"key": KEY}, {"environment_type": "staging"},
        {"inherited_settings": {FIELD: {"value": "1"}}},
    ):  # fmt: skip
        answer = save(admin, env, **{FIELD: "5"}, **extra)
        assert answer.status_code == 400, extra
        assert not SettingValue.objects.exists(), extra
    assert save(admin, env, **{FIELD: "5"}).status_code == 200
    assert (stored(env), stored(other), stored(env.client)) == ({"": "5"}, {}, {})
    setting.refresh_from_db()
    assert setting.value is None  # an own value never writes the global one


def test_attack_05_a_level_a_type_or_a_setting_that_has_none_is_refused(declare, admin):
    declare("sample.on_servers", levels=["server"])
    plain = declare("sample.plain", levels=["client"])
    typed = declare(KEEP, levels=["client", "environment"], environment_types=TYPES[:2])
    env = make_env("production")
    for record, name in [
        (env.client, "sample__on_servers"),
        (make_host(), "sample__plain"),
        (env.client, "base__list_page_size"),
        (env.client, "base__session_idle_minutes"),
        (env.client, "sample__keep"),  # say which type
        (env.client, "sample__keep__development"),
        (env.client, "sample__plain__production"),
    ]:
        assert save(admin, record, **{name: "50"}).status_code == 400, name
    assert save(admin, env.client, sample__plain="5").status_code == 200  # the control
    wrong = [
        (Setting.objects.get(key="base.list_page_size"), env.client, ""),
        (plain, env, ""),
        (plain, env.client, "production"),
        (typed, env.client, ""),
        (typed, env.client, "development"),
        (typed, env, "staging"),  # this environment is production
        (plain, Client(name="New", slug="new"), ""),
        (plain, make_user("somebody"), ""),
    ]
    for setting, record, kind in wrong:
        with pytest.raises((ValueError, TypeError)):
            services.change_own(admin, setting, record, "50", kind)
    assert SettingValue.objects.count() == 1


def test_attack_05b_a_level_put_by_hand_on_a_setting_that_protects_shiso_stores_nothing(admin):
    key = "base.session_idle_minutes"
    Setting.objects.filter(key=key).update(levels=["client"])
    with pytest.raises(ValueError, match="everybody"):
        services.change_own(admin, Setting.objects.get(key=key), make_env().client, "50")
    assert not SettingValue.objects.exists()


def test_attack_08_a_service_account_and_its_token_are_not_an_administrator(declare, admin, person):
    declare()
    env, server = make_env(), make_host()
    assert save(admin, env, **{FIELD: SECRET}).status_code == 200
    account = User.objects.create(
        username="robot", is_service_account=True, service_account_owner=admin
    )
    Grant.objects.create(user=account, role=Role.objects.get(key="developer"), client=env.client)
    _, raw = accounts.issue_api_token(admin, account)
    from rest_framework.test import APIClient

    api = APIClient(HTTP_AUTHORIZATION=f"Bearer {raw}")
    read = api.get(address(env))
    assert read.status_code == 200 and SECRET.encode() not in read.content
    assert b"sample__" not in read.content
    for record in (env, env.client, server):
        answer = api.patch(address(record), {FIELD: "5"}, format="json")
        assert answer.status_code in (403, 404)
    assert api.get(SECTION).status_code == 404
    assert api.patch(SECTION, {FIELD: "5"}, format="json").status_code == 404
    assert stored(env) == {"": SECRET} and SettingValue.objects.count() == 1
    assert Setting.objects.get(key=KEY).value is None


def test_attack_08b_an_administrator_without_two_step_sign_in_is_not_one_yet(
    declare, admin, person
):
    declare()
    env = make_env()
    assert save(admin, env, **{FIELD: SECRET}).status_code == 200
    require_mfa_for("administrator")  # so the developer in them still sees the page
    late = person("late", env.client)
    Grant.objects.create(user=late, role=Role.objects.get(key="administrator"))
    Authenticator.objects.filter(user=late).delete()  # the helper gives everyone the app
    text = json.dumps(shown(late, env))
    assert SECRET not in text and "sample__" not in text and "inherited_" not in text
    assert save(late, env, **{FIELD: "5"}).status_code in (400, 403)
    assert api_as(late).get(SECTION).status_code == 404
    assert api_as(late).patch(SECTION, {FIELD: "5"}, format="json").status_code == 404
    assert stored(env) == {"": SECRET} and Setting.objects.get(key=KEY).value is None


def test_attack_09_history_and_chatter_tell_nobody_a_value(declare, admin, person):
    declare()
    env = make_env()
    ann = person("ann", env.client)
    for record in (env.client, env.project, env):
        assert (
            save(admin, record, **{FIELD: SECRET, "name": f"Renamed {record.pk}"}).status_code
            == 200
        )
        thread = f"/api/v1/mail/threads/{record._meta.label_lower}/{record.pk}/messages/"
        for who in (ann, admin):
            text = api_as(who).get(thread).content
            assert (
                SECRET.encode() not in text and b"sample__" not in text and KEY.encode() not in text
            )
    assert len(events()) == 3
    for url in (
        "/api/v1/models/audit.auditevent/",
        f"/api/v1/models/audit.auditevent/{events()[0].pk}",
    ):
        refused = api_as(ann).get(url)
        assert refused.status_code in (403, 404) and SECRET.encode() not in refused.content
    updated = AuditEvent.objects.get(action="client.updated")
    assert updated.detail["fields"] == "name"  # the settings have their own rows


@pytest.mark.parametrize("text", ["<script>alert(1)</script>", "one\ntwo", "a" * 500])
def test_attack_10_a_text_stays_plain_text(declare, admin, text):
    declare("sample.text", type="text", default="")
    env = make_env()
    rename(env.client, "<b>Acme</b>")
    assert save(admin, env.client, sample__text=text).status_code == 200
    given = shown(admin, env)
    assert given["sample__text"] is None
    assert given["inherited_settings"]["sample__text"] == {
        "value": text,
        "source": {"level": "client", "id": str(env.client.pk), "name": "<b>Acme</b>"},
    }


def test_attack_11_a_body_that_makes_no_sense_gets_a_clear_refusal(declare, admin):
    declare()
    declare("sample.text", type="text", default="")
    env = make_env()
    for body in (
        {FIELD: "a" * 10_000}, {FIELD: "1" * 10_000}, {FIELD: {"value": 1}}, {FIELD: [1]},
        {FIELD: True}, {FIELD: "many"}, {FIELD: 1.5}, {FIELD: "5\x00"},
        {"sample__text": "a" * 501}, {"sample__text": "a\x00"},
        {f"sample__n{n}": "1" for n in range(10_000)},
    ):  # fmt: skip
        for answer in (save(admin, env, **body), api_as(admin).patch(SECTION, body, format="json")):
            assert answer.status_code == 400, (str(body)[:60], answer.status_code)
    for nonsense in ([], [FIELD], "text", 5):
        assert api_as(admin).patch(SECTION, nonsense, format="json").status_code == 400
        assert api_as(admin).patch(address(env), nonsense, format="json").status_code == 400
    assert not SettingValue.objects.exists() and Setting.objects.get(key=KEY).value is None
    assert save(admin, env, **{FIELD: 5}).status_code == 200  # a JSON number is its text
    assert stored(env) == {"": "5"}


def test_attack_12_an_administrator_who_lost_the_role_is_refused(declare, admin):
    declare()
    env = make_env()
    assert shown(admin, env)[FIELD] is None
    Grant.objects.filter(user=admin).delete()
    assert save(admin, env, **{FIELD: "5"}).status_code in (403, 404)
    assert api_as(admin).patch(SECTION, {FIELD: "5"}, format="json").status_code == 404
    assert not SettingValue.objects.exists() and Setting.objects.get(key=KEY).value is None


def test_attack_14_only_the_services_write_values_and_no_data_file_does():
    verbs = "create|update|delete|bulk_create|bulk_update|get_or_create|update_or_create"
    writes = re.compile(
        rf"SettingValue\([^m]|SettingValue\.objects[^\n]*\b({verbs})\("
        rf"|Setting\.objects[^\n]*\b({verbs})\("
        r"|\bsetting\.(value|type_values)(\[[^\]]*\])? = "
    )
    found = sorted(
        p.relative_to(PLATFORM).as_posix()
        for p in PLATFORM.rglob("*.py")
        if not {"tests", "migrations"} & set(p.relative_to(PLATFORM).parts)
        and writes.search(p.read_text("utf-8"))
    )
    assert found == ["base/configuration/services.py"]


def test_attack_14b_a_data_file_that_brings_an_own_value_is_refused_with_file_and_line(tmp_path):
    from django.conf import settings

    from base.view_engine import data_files

    folder = tmp_path / "sample"
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "values.xml").write_text(
        '<odoo><data>\n<record id="v" model="configuration.SettingValue">\n'
        '<field name="setting" ref="base.configuration_setting_list_page_size"/>\n'
        '<field name="model">tenancy.Client</field><field name="record_id">1</field>\n'
        '<field name="value">5</field></record></data></odoo>'
    )
    manifest = {"depends": ["base"], "data": ["data/values.xml"]}
    module = SimpleNamespace(name="sample", path=folder, manifest=manifest, apps=())
    base = next(m for m in settings.SHISO_MODULES if m.name == "base")
    with pytest.raises(ImproperlyConfigured, match=r"values\.xml:2.*administrator"):
        data_files.load_data([base, module])
    assert not SettingValue.objects.exists()


def test_attack_15_production_to_staging_and_back_leaves_every_step_in_the_audit_log(
    declare, admin
):
    declare(KEEP, levels=["environment"], environment_types=TYPES)
    env = make_env("production")
    assert save(admin, env, **{PRODUCTION: "30"}).status_code == 200
    assert save(admin, env, kind="staging").status_code == 200
    assert save(admin, env, kind="production").status_code == 200
    assert stored(env, KEEP) == {}
    assert shown(admin, env)[PRODUCTION] is None  # the old value does not come back
    log = AuditEvent.objects.filter(
        target_type="tenancy.environment", target_id=str(env.pk)
    ).order_by("pk")
    assert [e.action for e in log] == [
        "setting.own_changed", "setting.own_removed", "environment.updated", "environment.updated",
    ]  # fmt: skip


def test_attack_16_a_section_is_there_for_administrators_only(declare, admin, person):
    declare()
    ann = person("ann", make_env().client)
    bob = person("bob", None, "add_servers", "discover_hosts")
    assert api_as(admin).get(SECTION).status_code == 200  # the control
    for who in (ann, bob, make_user("nobody")):
        api = api_as(who)
        for answer in (api.get(SECTION), api.patch(SECTION, {FIELD: "5"}, format="json")):
            assert answer.status_code == 404, who
            assert answer.content == api.get("/api/v1/settings/nothing").content
    from rest_framework.test import APIClient

    assert APIClient().get(SECTION).status_code in (401, 403)
    assert Setting.objects.get(key=KEY).value is None


def test_attack_17_a_section_changes_only_its_own_settings(declare, admin):
    declare()
    declare("other.number", section="other")
    api = api_as(admin)
    for name in ("other__number", "base__list_page_size", "base__session_idle_minutes", KEY, "id"):
        answer = api.patch(SECTION, {name: "50", FIELD: "5"}, format="json")
        assert answer.status_code == 400, name
    assert Setting.objects.get(key=KEY).value is None
    for section in ("nothing", "sampl", "Sample", "configuration"):
        assert api.get(f"/api/v1/settings/{section}").status_code == 404
        assert api.patch(f"/api/v1/settings/{section}", {}, format="json").status_code == 404
    for method in (api.post, api.put, api.delete):
        assert method(SECTION).status_code == 405


# ---- Saving on a record ----------------------------------------------------------------------


@pytest.mark.parametrize("level", LEVELS)
def test_an_administrator_gives_a_record_a_value_and_takes_it_back(declare, admin, level):
    declare()
    record = of_each(make_env())[level]
    before = shown(admin, record)
    assert before[FIELD] is None
    assert before["inherited_settings"] == {FIELD: {"value": "100", "source": None}}
    answer = save(admin, record, **{FIELD: "200"})
    assert answer.status_code == 200, answer.content
    assert answer.json()[FIELD] == "200"
    assert values.settings_value(KEY, record) == 200
    assert save(admin, record, **{FIELD: "200"}).status_code == 200  # nothing changed, no row
    for empty in ("", None):
        assert save(admin, record, **{FIELD: empty}).status_code == 200
        assert (shown(admin, record)[FIELD], stored(record)) == (None, {})
        assert save(admin, record, **{FIELD: "200"}).status_code == 200
    changes = [(e.actor, e.target_type, e.target_id, e.detail) for e in events()]
    who = (admin, record._meta.label_lower, str(record.pk))
    given = {"key": KEY, "old": "", "new": "200", "inherited": "100"}
    back = {"key": KEY, "old": "200", "new": "", "inherited": "100"}
    assert changes == [(*who, d) for d in (given, back, given, back, given)]


@pytest.mark.parametrize("level", LEVELS)
def test_a_save_that_names_no_setting_writes_none(declare, admin, level):
    declare()
    record = of_each(make_env())[level]
    assert save(admin, record, name="Renamed").status_code == 200
    record.refresh_from_db()
    assert record.name == "Renamed"
    assert not SettingValue.objects.exists() and not events()


def test_a_value_equal_to_the_inherited_one_is_a_choice(declare, admin):
    declare()
    env = make_env()
    assert save(admin, env, **{FIELD: "100"}).status_code == 200
    assert stored(env) == {"": "100"} and len(events()) == 1
    assert save(admin, env.client, **{FIELD: "7"}).status_code == 200
    assert values.settings_value(KEY, env) == 100


@pytest.mark.parametrize("level", LEVELS)
def test_the_hard_range_refuses_and_the_suggested_one_is_noted(declare, admin, level):
    declare(floor=10, ceiling=1000, minimum=50, maximum=500)
    record = of_each(make_env())[level]
    for raw, says in (("9", "at least 10"), ("1001", "at most 1,000")):
        answer = save(admin, record, **{FIELD: raw, "name": "Other"})
        assert answer.status_code == 400 and says in answer.json()[FIELD][0]
    record.refresh_from_db()
    assert record.name != "Other" and not SettingValue.objects.exists()
    assert save(admin, record, **{FIELD: "501"}).status_code == 200
    assert events()[0].detail["out_of_range"] is True


def test_two_open_forms_that_change_two_settings_both_keep_their_change(declare, admin):
    declare()
    declare("sample.other")
    env = make_env()
    assert save(admin, env, **{FIELD: "1"}).status_code == 200
    assert save(admin, env, sample__other="2").status_code == 200
    given = shown(admin, env)
    assert (given[FIELD], given["sample__other"]) == ("1", "2")


def test_the_source_is_the_nearest_record_above_by_name(declare, servers, admin):
    declare()
    env = make_env()
    server = make_host(name="web-1")
    servers[env.pk] = server
    for record, raw in ((env.client, "3"), (server, "2")):
        assert save(admin, record, **{FIELD: raw}).status_code == 200
    source = {"level": "server", "id": str(server.pk), "name": "web-1"}
    assert shown(admin, env)["inherited_settings"][FIELD] == {"value": "2", "source": source}
    source = {"level": "client", "id": str(env.client.pk), "name": env.client.name}
    assert shown(admin, env.project)["inherited_settings"][FIELD] == {
        "value": "3",
        "source": source,
    }


def test_a_new_record_takes_no_setting(declare, admin):
    declare()
    env = make_env()
    for url, body, level in (
        ("tenancy.client/", {"name": "N", "slug": "n"}, "client"),
        ("tenancy.project/", {"name": "N", "client": env.client.pk}, "project"),
        ("tenancy.environment/", {"name": "N", "kind": "staging", "project": env.project.pk},
         "environment"),
        ("agents.host/", {"name": "N"}, "server"),
    ):  # fmt: skip
        url = f"/api/v1/models/{url}"
        answer = api_as(admin).post(url, {**body, FIELD: "5"}, format="json")
        assert answer.status_code == 400, url
        assert answer.json() == {FIELD: [f"Save the {level} first."]}
        assert api_as(admin).post(url, body, format="json").status_code == 201
    assert not SettingValue.objects.exists()


def test_the_type_and_a_value_for_the_new_type_are_saved_together(declare, admin):
    declare(KEEP, levels=["client", "environment"], environment_types=TYPES)
    env = make_env("production")
    assert save(admin, env, **{PRODUCTION: "30"}).status_code == 200
    given = shown(admin, env)
    assert given[PRODUCTION] == "30" and set(given["inherited_settings"]) == {
        f"sample__keep__{kind}"
        for kind in TYPES  # the form shows another type before saving
    }
    refused = save(admin, env, kind="staging", **{PRODUCTION: "31"})
    assert refused.status_code == 400 and PRODUCTION in refused.json()
    assert save(admin, env, **{STAGING: "4"}).status_code == 400  # it is production still
    env.refresh_from_db()
    assert (env.kind, stored(env, KEEP)) == ("production", {"production": "30"})
    assert save(admin, env, kind="staging", **{STAGING: "4"}).status_code == 200
    env.refresh_from_db()
    assert (env.kind, stored(env, KEEP)) == ("staging", {"staging": "4"})
    assert events()[-1].detail["environment_type"] == "staging"


def test_a_record_without_such_a_setting_sends_what_it_sent_before(declare, admin):
    declare(levels=["client"])
    env = make_env()
    assert "inherited_settings" in shown(admin, env.client)
    for record in (env.project, env, make_host()):
        given = shown(admin, record)
        assert "inherited_settings" not in given and FIELD not in given


def test_the_api_description_names_the_fields(declare):
    from tests.test_openapi import generate

    declare()
    parts = json.loads(generate())["components"]["schemas"]
    for level in ("Client", "Project", "Environment", "Host"):
        assert FIELD in parts[f"{level}Detail"]["properties"]
    for part in ("ClientList", "Project", "Environment", "Host", "HostCreateRequest"):
        assert FIELD not in parts[part]["properties"]


def test_a_check_of_a_module_is_given_the_record(declare, admin, monkeypatch):
    declare()
    env = make_env()
    asked: list[Any] = []

    def check(raw: str, record: Any = None) -> None:
        asked.append(record)
        if raw == "13":
            raise ValueError(f"is not for {record}")

    monkeypatch.setitem(services.CHECKS, KEY, check)
    assert save(admin, env.client, **{FIELD: "13"}).status_code == 400
    assert save(admin, env.client, **{FIELD: "14"}).status_code == 200
    assert set(asked) == {env.client}
    asked.clear()
    services.change(admin, Setting.objects.get(key=KEY), "15")
    assert asked == [None]


def test_a_check_that_refuses_at_the_last_moment_undoes_the_whole_save(declare, admin, monkeypatch):
    """Between the check of the form and the save, under the lock, the answer can change."""
    declare()
    client = make_env().client
    asked: list[str] = []

    def check(raw: str, record: Any = None) -> None:
        asked.append(raw)
        if len(asked) > 1:
            raise ValueError("is taken")

    monkeypatch.setitem(services.CHECKS, KEY, check)
    answer = save(admin, client, **{FIELD: "5", "name": "Other"})
    assert answer.status_code == 400 and answer.json() == {FIELD: ["The value is taken."]}
    client.refresh_from_db()
    assert client.name != "Other" and not SettingValue.objects.exists() and not events()


# ---- A section, for everybody ----------------------------------------------------------------


def test_a_section_is_read_and_saved_as_a_whole(declare, admin):
    declare()
    declare("sample.on", type="bool", default="true", levels=[])
    declare(KEEP, environment_types=TYPES, type_defaults={"staging": "4"})
    api = api_as(admin)
    body = api.get(SECTION).json()
    names = {FIELD, "sample__on", *(f"sample__keep__{kind}" for kind in TYPES)}
    assert {name: body[name] for name in names} == dict.fromkeys(names)
    assert body["inherited_settings"][STAGING] == {"value": "4", "source": None}
    answer = api.patch(
        SECTION, {FIELD: "5", "sample__on": "false", PRODUCTION: "30"}, format="json"
    )
    assert answer.status_code == 200, answer.content
    assert (answer.json()[FIELD], answer.json()[PRODUCTION]) == ("5", "30")
    assert [e.detail for e in events("setting.changed")] == [
        {"key": KEEP, "environment_type": "production", "old": "100", "new": "30"},
        {"key": KEY, "old": "100", "new": "5"},
        {"key": "sample.on", "old": "true", "new": "false"},
    ]
    keep = Setting.objects.get(key=KEEP)
    assert (keep.type_values, keep.value) == ({"production": "30"}, None)


def test_a_value_of_a_section_that_equals_the_default_is_a_choice(declare, admin):
    declare()
    declare(KEEP, environment_types=TYPES)
    api = api_as(admin)
    for _ in range(2):  # the second time it is chosen already
        answer = api.patch(SECTION, {FIELD: "100", STAGING: "100"}, format="json")
        assert answer.status_code == 200
        assert (answer.json()[FIELD], answer.json()[STAGING]) == ("100", "100")
    assert Setting.objects.get(key=KEY).value == "100" and len(events("setting.changed")) == 2


def test_one_impossible_value_stores_nothing_and_every_error_is_named(declare, admin):
    declare(floor=10)
    declare("sample.on", type="bool", default="true", levels=[])
    declare("sample.fine", levels=[])
    answer = api_as(admin).patch(
        SECTION, {FIELD: "9", "sample__on": "maybe", "sample__fine": "5"}, format="json"
    )
    assert answer.status_code == 400 and set(answer.json()) == {FIELD, "sample__on"}
    assert not Setting.objects.filter(section="sample", value__isnull=False).exists()
    assert not events("setting.changed")


@pytest.mark.parametrize("empty", ["", None])
def test_an_emptied_field_of_a_section_goes_back_to_the_default(declare, admin, empty):
    declare()
    declare(KEEP, environment_types=TYPES)
    declare("sample.text", type="text", default="start", levels=[])
    api = api_as(admin)
    given = {FIELD: "5", PRODUCTION: "30", STAGING: "3", "sample__text": "mine"}
    assert api.patch(SECTION, given, format="json").status_code == 200
    back = api.patch(SECTION, dict.fromkeys([FIELD, PRODUCTION, "sample__text"], empty),
                     format="json")  # fmt: skip
    assert back.status_code == 200 and back.json()[FIELD] is None
    assert Setting.objects.get(key=KEY).value is None
    assert Setting.objects.get(key="sample.text").value is None
    assert Setting.objects.get(key=KEEP).type_values == {"staging": "3"}
    assert len(events("setting.changed")) == 7
    assert events("setting.changed")[-1].detail == {
        "key": "sample.text", "old": "mine", "new": "start",
    }  # fmt: skip
    Setting.objects.filter(key=KEY).update(default="250")  # a later release
    values.forget()
    assert values.settings_value(KEY, make_env()) == 250
    assert api.patch(SECTION, {FIELD: empty}, format="json").status_code == 200
    assert len(events("setting.changed")) == 7  # nothing was chosen, so nothing changed


def test_a_section_names_each_record_that_differs_once(declare, admin):
    declare()
    declare("sample.other", levels=["client"])
    declare("other.number", section="other")
    env, server = make_env(), make_host(name="web-1")
    rename(env.client, "Acme")
    assert (
        save(admin, env.client, sample__other="2", other__number="9", **{FIELD: "1"}).status_code
        == 200
    )
    assert save(admin, server, **{FIELD: "3"}).status_code == 200
    assert api_as(admin).get(SECTION).json()["different_for"] == [
        {"model": "tenancy.client", "level": "client", "id": str(env.client.pk), "name": "Acme",
         "settings": [FIELD, "sample__other"], "values": {FIELD: "1", "sample__other": "2"}},
        {"model": "agents.host", "level": "server", "id": str(server.pk), "name": "web-1",
         "settings": [FIELD], "values": {FIELD: "3"}},
    ]  # fmt: skip


def test_empty_text_stays_a_value_on_configuration(admin):
    text = Setting.objects.create(key="sample.plain", label="x", type="text", default="start")
    url = f"/api/v1/models/configuration.setting/{text.pk}"
    assert api_as(admin).patch(url, {"value": ""}, format="json").status_code == 200
    text.refresh_from_db()
    assert text.value == ""


# ---- Two at the same moment, and what a rolled back change leaves ----------------------------


def in_thread(run: Any) -> threading.Thread:
    def work() -> None:
        try:
            run()
        finally:
            connection.close()

    thread = threading.Thread(target=work)
    thread.start()
    return thread


@pytest.fixture
def committed(declare, transactional_db):
    """A setting and an environment that other connections see too."""
    from base.tests.m02_world import ensure_roles

    ensure_roles()
    declare()
    declare(KEEP, levels=["client", "environment"], environment_types=TYPES)
    return make_env("production")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["delete", "type"])
def test_a_write_that_meets_a_delete_or_a_change_of_type_stores_nothing(committed, change):
    env, admin = committed, make_admin("racer")
    result: list[Any] = []

    def write() -> None:
        try:
            services.change_own(admin, Setting.objects.get(key=KEEP), env, "30", "production")
        except Exception as exc:
            result.append(exc)
        else:
            result.append(None)

    with transaction.atomic():
        fresh = Environment.objects.get(pk=env.pk)
        if change == "delete":
            fresh.delete()
        else:
            fresh.kind = "staging"
            fresh.save()
        thread = in_thread(write)
        thread.join(1)
        assert thread.is_alive()  # it waits for the row of the record
    thread.join(20)
    assert not thread.is_alive()
    kind = Environment.DoesNotExist if change == "delete" else ValueError
    assert isinstance(result[0], kind), result
    assert not SettingValue.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_a_value_that_is_rolled_back_is_never_served(committed):
    env, admin = committed, make_admin("roller")
    setting = Setting.objects.get(key=KEY)
    assert values.settings_value(KEY, env) == 100
    with pytest.raises(RuntimeError), transaction.atomic():
        services.change_own(admin, setting, env, "5")
        assert values.settings_value(KEY, env) == 5
        raise RuntimeError
    assert values.settings_value(KEY, env) == 100
    with transaction.atomic():
        services.change_own(admin, setting, env, "6")
        assert values.settings_value(KEY, env) == 6
        with pytest.raises(RuntimeError), transaction.atomic():
            services.change_own(admin, setting, env, "7")
            assert values.settings_value(KEY, env) == 7
            raise RuntimeError
        assert values.settings_value(KEY, env) == 6
    assert values.settings_value(KEY, env) == 6


@pytest.mark.django_db(transaction=True)
def test_another_thread_sees_a_change_when_it_is_committed_and_then_at_once(committed):
    env, admin = committed, make_admin("threads")
    read: list[Any] = []

    def look() -> None:
        in_thread(lambda: read.append(values.settings_value(KEY, env))).join(20)

    with transaction.atomic():
        services.change_own(admin, Setting.objects.get(key=KEY), env, "5")
        assert values.settings_value(KEY, env) == 5
        look()  # and it keeps the old value for everybody
        assert values.settings_value(KEY, env) == 5
    look()
    assert read == [100, 5]
    assert values.settings_value(KEY, env) == 5
