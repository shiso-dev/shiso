"""A setting that declares levels can have a value of its own on a client, project, environment or
server; the nearest one counts, and one client's value never counts for another.

The settings and the server lookups are declared here: no module declares one with levels yet.
Values are written straight into the table; `test_settings_own_values.py` writes them as a
person does.
"""

import re
import time
import uuid
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.test.utils import CaptureQueriesContext

from base import configurable
from base.configuration import values
from base.configuration.models import Setting
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.invitations_grants_helpers import make_user as make_person
from base.tracking import track
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db
KEY = "sample.memory_mb"
LEVELS = ["environment", "server", "project", "client"]  # nearest first
COMBINATIONS = [list(c) for n in range(1, 5) for c in combinations(LEVELS, n)]
PLATFORM = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh_cache():
    """A rolled-back test fires no save signal, so the cache would carry its values on."""
    values.forget()
    yield
    values.forget()


def own_values() -> Any:
    return apps.get_model("configuration", "SettingValue").objects


def declare(key: str = KEY, *, levels: list[str], **fields: Any) -> Setting:
    given = {"type": "int", "default": "100", "section": "sample", "label": key, **fields}
    return Setting.objects.create(key=key, levels=levels, **given)


def own(record: Any, value: Any, key: str = KEY, **fields: Any) -> Any:
    return own_values().create(
        setting=Setting.objects.get(key=key),
        model=record._meta.label,
        record_id=str(record.pk),
        value=str(value),
        **fields,
    )


def make_env(client: Client | None = None, project: Project | None = None) -> Environment:
    name = uuid.uuid4().hex[:10]
    client = client or (project.client if project else Client.objects.create(name=name, slug=name))
    project = project or Project.objects.create(client=client, name=name)
    return Environment.objects.create(project=project, client=client, name=name, kind="staging")


@pytest.fixture
def lookup(monkeypatch):
    """Says which server is meant for a key, as a module does that overrides the method: a dict of
    environment id to server, or a function. Returns the environments it was asked for."""

    def register(answer: Any, key: str = KEY) -> list[Any]:
        asked: list[Any] = []

        def server_of(environment: Any) -> Any:
            asked.append(environment.pk)
            return answer(environment) if callable(answer) else answer.get(environment.pk)

        found = {**Environment.setting_servers(), key: server_of}
        monkeypatch.setattr(Environment, "setting_servers", classmethod(lambda cls: found))
        return asked

    return register


# ---- One client's value never counts for another ---------------------------------------------


def test_attack_01_two_clients_each_get_their_own_value():
    declare(levels=["client", "project", "environment"])
    a, b, c = make_env(), make_env(), make_env()
    own(a.client, 1)
    own(b.client, 2)
    assert [values.settings_value(KEY, env) for env in (a, b, c)] == [1, 2, 100]
    own(a.project, 3)
    own(b, 4)
    assert [values.settings_value(KEY, env) for env in (a, b, c)] == [3, 4, 100]
    assert values.settings_value(KEY, a.client) == 1 and values.settings_value(KEY, b.client) == 2


def test_attack_02_the_same_number_on_another_kind_of_record_is_another_record(lookup):
    """Client 7, project 7, environment 7 and server 7 share nothing but the number."""
    declare(levels=LEVELS)
    env, other = make_env(), make_env()
    pk = 900_001
    lookup({env.pk: make_host(pk=pk)})
    Client.objects.create(pk=pk, name="Same number", slug="same-number")
    project = Project.objects.create(pk=pk, client=other.client, name="Same number")
    twin = Environment.objects.create(
        pk=pk, project=project, client=other.client, name="Same number", kind="staging"
    )
    own(twin, 1)
    own(project, 2)
    own(Client.objects.get(pk=pk), 3)
    assert values.settings_value(KEY, env) == 100
    assert values.settings_value(KEY, Host.objects.get(pk=pk)) == 100


def test_attack_03_environments_of_two_clients_on_one_server_share_only_the_servers_value(lookup):
    declare(levels=LEVELS)
    a, b = make_env(), make_env()
    shared = make_host()
    lookup({a.pk: shared, b.pk: shared})
    own(a.client, 1)
    own(a.project, 2)
    assert (values.settings_value(KEY, a), values.settings_value(KEY, b)) == (2, 100)
    own(shared, 50)
    assert (values.settings_value(KEY, a), values.settings_value(KEY, b)) == (50, 50)
    own(a, 3)
    assert (values.settings_value(KEY, a), values.settings_value(KEY, b)) == (3, 50)


def test_attack_04_two_environments_of_one_client_on_two_servers_get_each_its_servers_value(lookup):
    declare(levels=LEVELS)
    a = make_env()
    b = make_env(project=a.project)
    first, second = make_host(), make_host()
    lookup({a.pk: first, b.pk: second})
    own(first, 10)
    assert (values.settings_value(KEY, a), values.settings_value(KEY, b)) == (10, 100)
    own(second, 20)
    assert (values.settings_value(KEY, a), values.settings_value(KEY, b)) == (10, 20)


def test_attack_05_a_failing_lookup_is_never_answered_with_a_value_from_above(lookup):
    declare(levels=LEVELS)
    env = make_env()
    own(env.client, 1)
    own(make_host(), 2)  # some server has a value, so the engine must ask

    def broken(environment: Any) -> Any:
        raise RuntimeError("two servers")

    lookup(broken)
    with pytest.raises(RuntimeError, match="two servers"):
        values.settings_value(KEY, env)
    with pytest.raises(RuntimeError, match="two servers"):
        values.explain(KEY, env)


@pytest.mark.parametrize("wrong", ["client", "unsaved", "class", "text", "number"])
def test_attack_06_a_lookup_that_returns_anything_but_a_server_is_an_error(lookup, wrong):
    declare(levels=LEVELS)
    env = make_env()
    own(env.client, 1)
    own(make_host(), 2)
    answers = {
        "client": env.client, "unsaved": Host(name="x"), "class": Host, "text": "1", "number": 0,
    }  # fmt: skip
    lookup(lambda environment: answers[wrong])
    with pytest.raises(values.WrongRead, match=KEY):
        values.settings_value(KEY, env)


def test_attack_07_a_missing_lookup_is_an_error_once_a_server_has_a_value():
    declare(levels=LEVELS)
    env = make_env()
    own(env.client, 1)
    assert values.settings_value(KEY, env) == 1
    own(make_host(), 2)
    with pytest.raises(values.WrongRead, match=KEY):
        values.settings_value(KEY, env)


def test_attack_08_a_forgotten_or_wrong_record_is_an_error_not_the_global_value():
    declare(levels=["client"])
    declare("sample.on_servers", levels=["server"])
    declare("sample.on_environments", levels=["environment"])
    env = make_env()
    for key, record in [
        (KEY, None),  # has levels, read without a record
        ("base.list_page_size", env),  # global, read with one
        ("base.list_page_size", env.client),
        ("sample.on_servers", env),  # say which server
        ("sample.on_servers", env.project),
        ("sample.on_environments", env.client),  # which of its environments?
        (KEY, make_host()),  # a server is under no client
        (KEY, make_person("somebody")),  # a record no setting can stand on
        (KEY, Client(name="New", slug="new")),  # not saved yet, so nobody's
        (KEY, env.client.pk),  # a number says nothing about whose it is
    ]:
        with pytest.raises(values.WrongRead, match=re.escape(key)):
            values.settings_value(key, record)
    for key, record in [("base.list_page_size", env), ("sample.on_servers", env)]:
        with pytest.raises(values.WrongRead, match=re.escape(key)):
            values.explain(key, record)
    with pytest.raises(values.UnknownSetting):
        values.settings_value("sample.nothing", env)


@pytest.mark.parametrize("holder", ["environment", "server", "project", "client", "global"])
def test_attack_09_a_value_that_cannot_be_read_stops_the_read_of_that_record_only(lookup, holder):
    declare(levels=LEVELS)
    env, other = make_env(), make_env()
    server = make_host()
    lookup({env.pk: server})
    records = {
        "environment": env, "server": server, "project": env.project, "client": env.client,
    }  # fmt: skip
    # a good value stands on every level above the bad one: none of them may be used instead
    for level in LEVELS[LEVELS.index(holder) + 1 :] if holder in LEVELS else []:
        own(records[level], 7)
    if holder == "global":
        Setting.objects.filter(key=KEY).update(value="many")
        values.forget()
    else:
        own(records[holder], "many")
    with pytest.raises(values.UnreadableValue, match=KEY) as caught:
        values.settings_value(KEY, env)
    if holder == "global":
        own(other, 5)
        assert values.settings_value(KEY, other) == 5  # its own value does not need the global one
    else:
        assert f"{holder} {records[holder].pk}" in str(caught.value)
        assert values.settings_value(KEY, other) == 100
    assert values.settings_value("base.list_page_size") == 25  # the cache still loads


def test_attack_10_a_value_outside_the_hard_range_counts_as_unreadable():
    declare(levels=["client"], floor=10, ceiling=20)
    env = make_env()
    own(env.client, 9)
    with pytest.raises(values.UnreadableValue, match="at least 10"):
        values.settings_value(KEY, env)


def test_attack_11_the_database_takes_no_empty_value_and_none_twice():
    declare(levels=["client"])
    client = make_env().client
    own(client, 1)
    for value in ("", "2"):
        with pytest.raises(IntegrityError), transaction.atomic():
            own(client if value else make_env().client, value)
    with pytest.raises(IntegrityError), transaction.atomic():
        own(client, 2, environment_type=None)  # two NULLs would pass the unique key


def test_attack_12_nobody_reaches_the_table_through_the_api():
    from base.accounts.authority import AuthorityContext
    from base.view_engine import access

    declare(levels=["client"])
    row = own(make_env().client, 123454321)
    admin, person = make_admin("levels-admin"), make_person("levels-person")
    for who in (admin, person):
        api = api_as(who)
        for url in (
            "/api/v1/models/configuration.settingvalue/",
            f"/api/v1/models/configuration.settingvalue/{row.pk}",
        ):
            answers = [
                api.get(url),
                api.post(url, {"value": "1"}, format="json"),
                api.patch(url, {"value": "1"}, format="json"),
                api.delete(url),
            ]
            for answer in answers:
                assert answer.status_code in (403, 404, 405), (who, url, answer.status_code)
        for url in (
            "/api/v1/models/configuration.setting/?search=123454321",
            "/api/v1/models/tenancy.client/?search=123454321",
        ):
            assert b"123454321" not in api.get(url).content.replace(url.encode(), b"")
    rows = access.load()
    label = "configuration.SettingValue"
    assert rows.refusal(label, "read", AuthorityContext.for_user(admin)) is None
    assert rows.refusal(label, "read", AuthorityContext.for_user(person))
    for change in ("write", "create", "unlink"):  # writing comes with its own checks and audit
        assert rows.refusal(label, change, AuthorityContext.for_user(admin))


def test_attack_13_only_the_settings_engine_touches_the_table():
    named = re.compile(r"\bSettingValue|configuration_settingvalue|\b(remove_)?own_values\b")
    found = sorted(
        str(p.relative_to(PLATFORM).as_posix())
        for p in PLATFORM.rglob("*.py")
        if not {"tests", "migrations"} & set(p.relative_to(PLATFORM).parts)
        and named.search(p.read_text("utf-8"))
    )
    assert found and all(name.startswith("base/configuration/") for name in found), found


# ---- Which value counts ----------------------------------------------------------------------


@pytest.mark.parametrize("levels", COMBINATIONS, ids="-".join)
def test_the_nearest_declared_value_counts(lookup, levels):
    declare(levels=levels)
    env, server = make_env(), make_host()
    lookup({env.pk: server})
    records = {
        "environment": env, "server": server, "project": env.project, "client": env.client,
    }  # fmt: skip
    stored = {level: own(record, n) for n, (level, record) in enumerate(records.items(), 1)}
    if levels == ["server"]:
        with pytest.raises(values.WrongRead, match="server"):
            values.settings_value(KEY, env)
        assert values.settings_value(KEY, server) == 2
        return
    for n, level in enumerate(LEVELS, 1):  # take the nearest away, one after the other
        if level in levels:
            assert values.settings_value(KEY, env) == n
        stored[level].delete()
    assert values.settings_value(KEY, env) == 100
    Setting.objects.get(key=KEY).delete()


def test_a_server_stands_between_environment_and_project_and_counts_for_nobody_above(lookup):
    declare(levels=LEVELS)
    env, server = make_env(), make_host()
    asked = lookup({env.pk: server})
    own(env.client, 4)
    own(server, 2)
    assert values.settings_value(KEY, env) == 2
    assert values.settings_value(KEY, env.project) == 4
    assert values.settings_value(KEY, env.client) == 4
    assert asked == [env.pk]  # a project's environments can run on several servers
    own(env.project, 3)
    assert values.settings_value(KEY, server) == 2
    assert values.settings_value(KEY, make_host()) == 100
    own(env, 1)
    assert values.settings_value(KEY, env) == 1


def test_an_environment_without_a_server_is_read_as_if_the_level_were_not_there(lookup):
    declare(levels=LEVELS)
    env = make_env()
    own(make_host(), 2)
    lookup({})
    assert values.settings_value(KEY, env) == 100
    own(env.client, 4)
    assert values.settings_value(KEY, env) == 4


def test_an_environment_that_moves_gets_the_new_servers_value_at_the_next_read(lookup):
    declare(levels=LEVELS)
    env, old, new = make_env(), make_host(), make_host()
    where = {env.pk: old}
    lookup(where)
    own(old, 10)
    own(new, 20)
    assert values.settings_value(KEY, env) == 10
    where[env.pk] = new
    assert values.settings_value(KEY, env) == 20


def test_a_server_has_a_value_for_each_type_and_the_environments_type_decides(lookup):
    declare(levels=LEVELS, environment_types=["production", "staging"])
    staging = make_env()
    production = make_env(project=staging.project)
    Environment.objects.filter(pk=production.pk).update(kind="production")
    production.refresh_from_db()
    server = make_host()
    asked = lookup({staging.pk: server, production.pk: server})
    own(server, 10, environment_type="production")
    own(staging.client, 4, environment_type="staging")
    assert values.settings_value(KEY, production) == 10
    assert values.settings_value(KEY, staging) == 4
    assert asked == [production.pk]  # no server has a value for staging, so nobody asks
    assert values.settings_value(KEY, server, "production") == 10
    assert values.settings_value(KEY, server, "staging") == 100
    with pytest.raises(values.WrongRead, match=KEY):
        values.settings_value(KEY, server)


def test_the_global_value_counts_where_nothing_else_stands():
    declare(levels=["client"])
    env = make_env()
    assert values.settings_value(KEY, env) == 100
    row = Setting.objects.get(key=KEY)
    row.value = "300"
    row.save()
    assert values.settings_value(KEY, env) == 300


def test_values_keep_their_type():
    env = make_env()
    declare(levels=["client"])
    declare("sample.on", levels=["client"], type="bool", default="true")
    declare("sample.text", levels=["client"], type="text", default="a")
    own(env.client, "false", "sample.on")
    own(env.client, "b", "sample.text")
    assert values.settings_value("sample.on", env) is False
    assert values.settings_value("sample.text", env) == "b"
    assert values.settings_value(KEY, env) == 100


def test_a_value_for_one_environment_type_does_not_count_for_a_setting_without_types():
    declare(levels=["client"])
    env = make_env()
    own(env.client, 7, environment_type="staging")
    assert values.settings_value(KEY, env) == 100


# ---- Queries, cache --------------------------------------------------------------------------


def test_200_environments_and_five_settings_need_two_queries_and_then_none():
    keys = [f"sample.s{n}" for n in range(5)]
    for key in keys:
        declare(key, levels=["client", "project", "environment"])
    first = make_env()
    Environment.objects.bulk_create(
        Environment(project=first.project, client=first.client, name=f"e{n}", kind="staging")
        for n in range(199)
    )
    own(first.client, 5, keys[0])
    environments = list(Environment.objects.filter(client=first.client))
    assert len(environments) == 200
    values.forget()
    with CaptureQueriesContext(connection) as empty:
        read = [values.settings_value(key, env) for env in environments for key in keys]
    assert len(empty) == 2, [q["sql"] for q in empty]
    assert read.count(5) == 200 and read.count(100) == 800
    with CaptureQueriesContext(connection) as full:
        [values.settings_value(key, env) for env in environments for key in keys]
    assert len(full) == 0


def test_without_a_setting_with_levels_the_own_values_are_not_read():
    values.forget()
    with CaptureQueriesContext(connection) as queries:
        values.settings_value("base.list_page_size")
    assert len(queries) == 1


def test_the_own_values_are_read_with_the_first_setting_that_has_levels():
    declare(levels=["client"])
    env = make_env()
    own(env.client, 7)
    values.forget()
    with CaptureQueriesContext(connection) as plain:
        values.settings_value("base.list_page_size")
    assert len(plain) == 1  # a setting with levels exists, and nobody asked for it
    with CaptureQueriesContext(connection) as levelled:
        assert values.settings_value(KEY, env) == 7
    assert len(levelled) == 2  # both tables again, so that neither is older than the other
    with CaptureQueriesContext(connection) as after:
        values.settings_value("base.list_page_size")
        assert values.settings_value(KEY, env) == 7
    assert len(after) == 0


def test_the_server_is_only_looked_up_when_its_value_could_count(lookup):
    declare(levels=LEVELS)
    declare("sample.other", levels=LEVELS)
    env = make_env()
    asked = lookup({})
    own(env.client, 1)
    own(make_host(), 9, "sample.other")
    values.settings_value(KEY, env)
    assert asked == []  # no server has a value for this key
    mine = own(env, 2)
    own(make_host(), 3)
    values.settings_value(KEY, env)
    assert asked == []  # the environment's own value counts before any server's
    mine.delete()
    values.settings_value(KEY, env)
    assert asked == [env.pk]
    values.settings_value(KEY, env)
    assert asked == [env.pk] * 2  # once for each read, never remembered


def test_a_change_counts_at_once_in_this_process():
    declare(levels=["client"])
    env = make_env()
    assert values.settings_value(KEY, env) == 100  # fills the cache
    row = own(env.client, 1)
    assert values.settings_value(KEY, env) == 1
    row.value = "2"
    row.save()
    assert values.settings_value(KEY, env) == 2
    row.delete()
    assert values.settings_value(KEY, env) == 100


def test_another_process_sees_a_change_when_the_cache_is_old(monkeypatch):
    declare(levels=["client"])
    env = make_env()
    row = own(env.client, 1)
    assert values.settings_value(KEY, env) == 1
    own_values().filter(pk=row.pk).update(value="2")  # as another process: no signal here
    assert values.settings_value(KEY, env) == 1
    later = time.monotonic() + 11
    monkeypatch.setattr(values, "TTL", 10.0)
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert values.settings_value(KEY, env) == 2


# ---- Where a value comes from ----------------------------------------------------------------


def test_explain_gives_the_own_value_the_one_without_it_and_where_that_stands(lookup):
    declare(levels=LEVELS)
    env, server = make_env(), make_host()
    lookup({env.pk: server})
    assert values.explain(KEY, env) == (None, "100", None)
    own(env.client, 4)
    client = ("client", str(env.client.pk))
    assert values.explain(KEY, env) == (None, "4", client)
    assert values.explain(KEY, env.client) == ("4", "100", None)
    assert values.explain(KEY, env.project) == (None, "4", client)
    own(env, 1)
    assert values.explain(KEY, env) == ("1", "4", client)
    own(server, 2)  # asked although the environment has a value: it is what would count without it
    assert values.explain(KEY, env) == ("1", "2", ("server", str(server.pk)))
    assert values.explain(KEY, env.project) == (None, "4", client)
    assert values.explain(KEY, server) == ("2", "100", None)


def test_explain_shows_a_value_that_cannot_be_read_so_it_can_be_put_right():
    declare(levels=["client"])
    client = make_env().client
    own(client, "many")
    assert values.explain(KEY, client) == ("many", "100", None)


# ---- When the record goes --------------------------------------------------------------------


@pytest.fixture
def two_of_each() -> dict[str, list[Any]]:
    declare(levels=LEVELS)
    first, second = make_env(), make_env()
    records: dict[str, list[Any]] = {
        "environment": [first, second],
        "project": [first.project, second.project],
        "client": [first.client, second.client],
        "server": [make_host(), make_host()],
    }
    for level in records:
        for record in records[level]:
            own(record, 1)
    return records


def left() -> set[tuple[str, str]]:
    return set(own_values().values_list("model", "record_id"))


def names(records: list[Any]) -> set[tuple[str, str]]:
    return {(r._meta.label, str(r.pk)) for r in records}


@pytest.mark.parametrize("bulk", [False, True], ids=["one", "bulk"])
def test_own_values_go_with_their_record_and_the_others_stay(two_of_each, bulk):
    for level in ("server", "environment", "project", "client"):  # children first: PROTECT
        gone, kept = two_of_each[level]
        gone_name, before = names([gone]), left()
        if bulk:
            type(gone).objects.filter(pk=gone.pk).delete()
        else:
            gone.delete()
        assert left() == before - gone_name, level
        assert names([kept]) <= left()


def test_a_bulk_delete_of_several_takes_the_values_of_each(two_of_each):
    Environment.objects.filter(pk__in=[e.pk for e in two_of_each["environment"]]).delete()
    assert not own_values().filter(model="tenancy.Environment").exists()
    assert own_values().count() == 6


def test_a_refused_or_rolled_back_delete_keeps_them(two_of_each):
    before = left()
    client, env = two_of_each["client"][0], two_of_each["environment"][0]
    with pytest.raises(ProtectedError):
        client.delete()
    with pytest.raises(RuntimeError), transaction.atomic():
        Environment.objects.get(pk=env.pk).delete()
        raise RuntimeError("something later fails")
    assert left() == before


def test_a_client_that_is_deactivated_and_comes_back_keeps_its_values(two_of_each):
    client = two_of_each["client"][0]
    before = left()
    for active in (False, True):
        client.is_active = active
        client.save()
        track(client, None)
        assert left() == before


def test_the_values_of_a_setting_go_with_the_setting(two_of_each):
    Setting.objects.get(key=KEY).delete()
    assert not own_values().exists()


# ---- A level that should not be there ----------------------------------------------------------


def test_a_level_put_by_hand_on_a_setting_that_protects_shiso_does_not_count():
    """The model refuses it; an update, or a data file that does not name the key, gets it in."""
    key = "base.session_idle_minutes"
    Setting.objects.filter(key=key).update(levels=["client"], value="45")
    client = make_env().client
    own(client, 9999, key=key)
    assert values.settings_value(key) == 45
    listed = api_as(make_admin("boss")).get("/api/v1/models/configuration.setting/")
    assert listed.status_code == 200


def test_two_models_of_one_level_are_refused_at_start(monkeypatch):
    """Client 7 and record 7 of the other model would share their values."""
    models = configurable.configurable_models()
    other = type("Other", (), {"settings_level": "client"})
    monkeypatch.setattr(configurable, "configurable_models", lambda: [*models, other])
    with pytest.raises(ImproperlyConfigured, match="same settings level"):
        apps.get_app_config("configuration").ready()
