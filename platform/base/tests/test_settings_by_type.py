"""A setting can have a value for each environment type (production, staging, development), globally
and on a client, project or environment. The type of the environment decides which one counts, and
the value of another type never does. A setting's declaration follows the release; a chosen value
stays.

The settings are declared here: no module declares one by type yet. Own values are written straight
into the table, because nothing writes them through a screen yet.
"""

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models.signals import pre_save

from base.accounts.models import ExternalId
from base.audit.models import AuditEvent
from base.configuration import services, values
from base.configuration.models import Setting, SettingValue
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tracking import track
from base.view_engine import data_files

pytestmark = pytest.mark.django_db
KEY = "sample.keep"
TYPES = ["production", "staging", "development"]
ABOVE = ["client", "project", "environment"]
LIST = "/api/v1/models/configuration.setting/"
HELP = "How long it is kept."


@pytest.fixture(autouse=True)
def _fresh_cache():
    """A rolled-back test fires no save signal, so the cache would carry its values on."""
    values.forget()
    yield
    values.forget()


def declare(key: str = KEY, **fields: Any) -> Setting:
    given = {
        "type": "int", "default": "100", "section": "sample", "label": key,
        "levels": ABOVE, "environment_types": TYPES,
    }  # fmt: skip
    return Setting.objects.create(key=key, **{**given, **fields})


def own(record: Any, value: Any, environment_type: str = "", key: str = KEY) -> SettingValue:
    return SettingValue.objects.create(
        setting=Setting.objects.get(key=key),
        model=record._meta.label,
        record_id=str(record.pk),
        environment_type=environment_type,
        value=str(value),
    )


def make_env(kind: str = "staging", project: Project | None = None) -> Environment:
    name = uuid.uuid4().hex[:10]
    if project is None:
        client = Client.objects.create(name=name, slug=name)
        project = Project.objects.create(client=client, name=name)
    return Environment.objects.create(project=project, client=project.client, name=name, kind=kind)


def one_of_each() -> dict[str, Environment]:
    """One project with an environment of each type."""
    first = make_env(TYPES[0])
    return {TYPES[0]: first, **{kind: make_env(kind, first.project) for kind in TYPES[1:]}}


def at(level: str, env: Environment) -> Any:
    return {"client": env.client, "project": env.project, "environment": env}[level]


def removed() -> list[tuple[Any, ...]]:
    return [
        (e.actor, e.target_type, e.target_id, e.detail)
        for e in AuditEvent.objects.filter(action="setting.own_removed").order_by("pk")
    ]


# ---- One type's value never counts for another -------------------------------------------------


def test_a_clients_own_value_for_production_never_counts_for_its_staging_environment():
    declare()
    kinds = one_of_each()
    own(kinds["production"].client, 30, "production")
    read = {kind: values.settings_value(KEY, env) for kind, env in kinds.items()}
    assert read == {"production": 30, "staging": 100, "development": 100}
    assert values.settings_value(KEY, make_env("production")) == 100  # another client


@pytest.mark.parametrize("kind", TYPES)
@pytest.mark.parametrize("level", ABOVE)
def test_on_each_level_the_column_of_the_environments_type_counts(level, kind):
    declare()
    env = make_env(kind)
    for n, other in enumerate(TYPES, 1):
        own(at(level, env), n, other)
    assert values.settings_value(KEY, env) == TYPES.index(kind) + 1
    SettingValue.objects.filter(environment_type=kind).delete()
    values.forget()
    assert values.settings_value(KEY, env) == 100  # two values of other types stand there


@pytest.mark.parametrize("kind", TYPES)
def test_the_nearest_value_of_that_type_counts(kind):
    declare()
    env = make_env(kind)
    other = next(k for k in TYPES if k != kind)
    own(env, 1, other)
    own(env.project, 2, other)
    own(env.client, 3, kind)
    assert values.settings_value(KEY, env) == 3
    own(env.project, 4, kind)
    assert values.settings_value(KEY, env) == 4
    own(env, 5, kind)
    assert values.settings_value(KEY, env) == 5


def test_a_global_value_of_a_type_counts_for_that_type_only():
    declare(type_values={"production": "60"}, type_defaults={"staging": "7"})
    kinds = one_of_each()
    read = {kind: values.settings_value(KEY, env) for kind, env in kinds.items()}
    assert read == {"production": 60, "staging": 7, "development": 100}


def test_without_a_type_in_the_row_an_own_value_counts_for_no_type():
    declare()
    declare("sample.plain", environment_types=[])
    env = make_env("production")
    own(env.client, 7)
    own(env.client, 8, "production", "sample.plain")
    assert values.settings_value(KEY, env) == 100
    assert values.settings_value("sample.plain", env) == 100


def test_a_value_chosen_before_the_setting_had_types_counts_until_a_type_gets_its_own():
    declare(value="40", type_values={"staging": "7"}, type_defaults={"production": "90"})
    read = {kind: values.settings_value(KEY, env) for kind, env in one_of_each().items()}
    assert read == {"production": 40, "staging": 7, "development": 40}


def test_the_limits_of_the_moment_of_saving_count():
    """An upgrade narrows them while the form is open."""
    row = declare(ceiling=1000, environment_types=[])
    Setting.objects.filter(pk=row.pk).update(ceiling=50)
    with pytest.raises(ValueError, match="at most 50"):
        services.change(make_admin(), row, "500")
    assert Setting.objects.get(pk=row.pk).value is None


def test_start_values_can_differ_by_type():
    declare("sample.on", type="bool", default="false", type_defaults={"production": "true"})
    declare("sample.at", type="time", default="02:00")
    declare(default="7", type_defaults={"staging": "4", "development": "3"})
    kinds = one_of_each()
    read = {
        key: [values.settings_value(key, kinds[kind]) for kind in TYPES]
        for key in ("sample.on", "sample.at", KEY)
    }
    assert read == {
        "sample.on": [True, False, False], "sample.at": ["02:00"] * 3, KEY: [7, 4, 3],
    }  # fmt: skip


# ---- Which type is meant -----------------------------------------------------------------------


def test_for_a_client_or_project_the_caller_names_the_type():
    declare()
    env = make_env()
    own(env.client, 30, "production")
    own(env.project, 5, "staging")
    assert values.settings_value(KEY, env.client, "production") == 30
    assert values.settings_value(KEY, env.project, "production") == 30
    assert values.settings_value(KEY, env.project, "staging") == 5
    assert values.settings_value(KEY, env.client, "staging") == 100


def test_a_forgotten_or_wrong_type_is_an_error_not_a_value():
    declare()
    declare("sample.two", environment_types=["production", "staging"])
    declare("sample.plain", environment_types=[])
    declare("sample.everybody", levels=[])
    env, dev = make_env("staging"), make_env("development")
    for key, record, kind in [
        (KEY, env.client, ""),  # which type?
        (KEY, env.project, ""),
        (KEY, env.client, "test"),  # no such type
        ("sample.two", dev, ""),  # this environment's type has no value
        ("sample.two", dev.client, "development"),
        (KEY, env, "production"),  # it is a staging environment
        ("sample.plain", env, "staging"),  # it does not differ by type
        ("sample.everybody", None, ""),
        ("sample.everybody", None, "test"),
        ("base.list_page_size", None, "production"),
    ]:
        with pytest.raises(values.WrongRead, match=key):
            values.settings_value(key, record, kind)
    assert values.settings_value("sample.everybody", None, "staging") == 100


def test_a_value_that_cannot_be_read_stops_the_read_of_its_type_only():
    declare(type_values={"development": "many"})
    kinds = one_of_each()
    own(kinds["production"].client, "many", "production")
    own(kinds["production"].client, 4, "staging")
    assert values.settings_value(KEY, kinds["staging"]) == 4
    for kind in ("production", "development"):
        with pytest.raises(values.UnreadableValue, match=KEY):
            values.settings_value(KEY, kinds[kind])


def test_explain_answers_for_each_type():
    declare(type_defaults={"production": "9"})
    env = make_env("staging")
    client = ("client", str(env.client.pk))
    own(env.client, 30, "production")
    own(env.client, 4, "staging")
    own(env, 2, "staging")
    assert values.explain(KEY, env) == ("2", "4", client)
    assert values.explain(KEY, env, "production") == (None, "30", client)  # if it changes type
    assert values.explain(KEY, env.client, "production") == ("30", "9", None)
    assert values.explain(KEY, env.client, "development") == (None, "100", None)
    for kind in ("", "test"):
        with pytest.raises(values.WrongRead, match=KEY):
            values.explain(KEY, env.client, kind)


def test_two_people_change_two_types_at_the_same_moment_and_both_stay():
    admin = make_admin()
    declare()
    first, second = Setting.objects.get(key=KEY), Setting.objects.get(key=KEY)  # two open forms
    services.change(admin, first, "30", "production")
    services.change(admin, second, "5", "staging")
    row = Setting.objects.get(key=KEY)
    assert (row.type_values, row.value) == ({"production": "30", "staging": "5"}, None)
    kinds = one_of_each()
    assert [values.settings_value(KEY, kinds[kind]) for kind in TYPES] == [30, 5, 100]
    changed = AuditEvent.objects.filter(action="setting.changed").order_by("pk")
    assert [e.detail for e in changed] == [
        {"key": KEY, "environment_type": "production", "old": "100", "new": "30"},
        {"key": KEY, "environment_type": "staging", "old": "100", "new": "5"},
    ]
    client = kinds["production"].client
    own(client, 1, "production")
    own(client, 2, "staging")
    assert [values.settings_value(KEY, kinds[kind]) for kind in TYPES] == [1, 2, 100]


def test_a_change_names_the_type_exactly_when_the_setting_has_types():
    admin = make_admin()
    declare(environment_types=["production", "staging"])
    for key, kind in [(KEY, ""), (KEY, "development"), ("base.list_page_size", "production")]:
        with pytest.raises(ValueError, match="type"):
            services.change(admin, Setting.objects.get(key=key), "30", kind)
    assert not AuditEvent.objects.filter(action="setting.changed").exists()


# ---- An environment that changes its type --------------------------------------------------------


@pytest.fixture
def values_of_production() -> Environment:
    """A production environment with two values by type, and one that counts for every type."""
    declare("sample.a")
    declare("sample.b")
    declare("sample.plain", environment_types=[])
    env = make_env("production")
    own(env, 1, "production", "sample.a")
    own(env, 2, "production", "sample.b")
    own(env, 3, "", "sample.plain")
    own(env.client, 4, "production", "sample.a")
    own(env.project, 5, "staging", "sample.a")
    own(make_env("production"), 6, "production", "sample.a")
    return env


def left(env: Environment) -> list[str]:
    rows = SettingValue.objects.filter(model="tenancy.Environment", record_id=str(env.pk))
    return sorted(rows.values_list("value", flat=True))


def test_a_change_of_type_through_the_api_removes_the_values_of_the_old_type(
    values_of_production,
):
    env, admin = values_of_production, make_admin()
    answer = api_as(admin).patch(
        f"/api/v1/models/tenancy.environment/{env.pk}", {"kind": "staging"}, format="json"
    )
    assert answer.status_code == 200, answer.content
    assert left(env) == ["3"]
    assert SettingValue.objects.count() == 4  # client, project and the other environment
    assert removed() == [
        (admin, "tenancy.environment", str(env.pk),
         {"key": f"sample.{name}", "environment_type": "production", "old": old})
        for name, old in (("a", "1"), ("b", "2"))
    ]  # fmt: skip
    env.refresh_from_db()
    assert values.settings_value("sample.a", env) == 5  # the new type's column counts from now
    assert values.settings_value("sample.plain", env) == 3


def test_a_rename_leaves_the_type_that_somebody_else_saves_meanwhile(values_of_production):
    env = values_of_production
    saves: list[Environment] = []

    def somebody_else(instance: Environment, **_: Any) -> None:
        if not saves:
            saves.append(instance)
            Environment.objects.filter(pk=env.pk).update(kind="staging")
            own(env, 7, "staging", "sample.a")

    pre_save.connect(somebody_else, sender=Environment)
    try:
        answer = api_as(make_admin()).patch(
            f"/api/v1/models/tenancy.environment/{env.pk}", {"name": "Renamed"}, format="json"
        )
    finally:
        pre_save.disconnect(somebody_else, sender=Environment)
    assert answer.status_code == 200, answer.content
    env.refresh_from_db()
    assert (len(saves), env.name, env.kind) == (1, "Renamed", "staging")
    assert left(env) == ["1", "2", "3", "7"] and removed() == []


def test_a_change_of_type_from_code_does_the_same_and_names_no_person(values_of_production):
    env = values_of_production
    env.kind = "development"
    env.save()
    track(env, None)
    assert left(env) == ["3"]
    assert [(actor, detail["old"]) for actor, _, _, detail in removed()] == [
        (None, "1"), (None, "2"),
    ]  # fmt: skip


def test_the_person_of_one_save_is_not_kept_for_the_next(values_of_production):
    from base.view_engine.model_api import save_audited

    env: Any = values_of_production
    admin = make_admin()

    class Saved:
        """What `save_audited` needs of a serializer."""

        instance, validated_data, fields = env, {"name": "Renamed"}, {"name": object()}

        def save(self) -> Any:
            env.name = "Renamed"
            env.save()
            return env

    save_audited(Saved(), admin)  # type: ignore[arg-type]
    env.kind = "staging"
    env.save()
    track(env, None)
    assert [actor for actor, *_ in removed()] == [None, None]


@pytest.mark.parametrize("how", ["name", "same type", "other fields"])
def test_a_save_that_keeps_the_type_removes_nothing(values_of_production, how):
    env = values_of_production
    env.name = "Renamed"
    if how == "other fields":
        env.kind = "staging"  # not saved
        env.save(update_fields=["name"])
    elif how == "same type":
        env.save(update_fields=["name", "kind"])
    else:
        env.save()
    track(env, None)
    assert left(env) == ["1", "2", "3"] and removed() == []


def test_the_type_that_is_stored_decides_not_the_one_the_code_read_before(values_of_production):
    env = values_of_production
    stale = Environment.objects.get(pk=env.pk)
    env.kind = "staging"
    env.save()
    track(env, None)
    own(env, 8, "staging", "sample.a")
    stale.save()  # writes production back
    track(stale, None)
    assert left(env) == ["3"]
    assert [d["environment_type"] for *_, d in removed()] == ["production"] * 2 + ["staging"]


def test_a_value_for_the_new_type_saved_with_the_change_stays(values_of_production):
    env = values_of_production
    with transaction.atomic():
        own(env, 9, "staging", "sample.a")
        env.kind = "staging"
        env.save()
        track(env, None)
    assert left(env) == ["3", "9"]
    assert values.settings_value("sample.a", env) == 9


def test_a_change_of_type_that_is_rolled_back_removes_nothing(values_of_production):
    env = values_of_production
    env.kind = "staging"
    with pytest.raises(RuntimeError), transaction.atomic():
        env.save()
        track(env, None)
        raise RuntimeError("something later fails")
    assert left(env) == ["1", "2", "3"] and removed() == []


@pytest.mark.django_db(transaction=True)
def test_type_and_values_change_together_or_not_at_all(values_of_production, monkeypatch):
    """Nobody opened a transaction, and the audit row cannot be written."""

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("no audit")

    env = values_of_production
    monkeypatch.setattr("base.audit.services.record", broken)
    env.kind = "staging"
    with pytest.raises(RuntimeError, match="no audit"):
        env.save()
    assert Environment.objects.get(pk=env.pk).kind == "production"
    assert left(env) == ["1", "2", "3"]


# ---- Declaring one -----------------------------------------------------------------------------


def declaration(**given: Any) -> dict[str, Any]:
    fields = {
        "key": KEY, "type": "int", "default": "1", "section": "sample", "help": HELP, **given,
    }  # fmt: skip
    return {name: value for name, value in fields.items() if value is not None}


DAYS = [("day", "Day"), ("week", "Week")]


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"environment_types": ["test"]}, "test"),
        ({"environment_types": "production"}, "list"),
        ({"environment_types": [["production"]]}, "production"),
        ({"environment_types": ["staging", "staging"]}, "twice"),
        ({"environment_types": ["staging"], "section": None}, "section"),
        ({"environment_types": ["staging"], "type_defaults": {"production": "3"}}, "production"),
        ({"environment_types": ["staging"], "type_defaults": {"staging": "many"}}, "staging"),
        ({"environment_types": ["staging"], "type_defaults": {"staging": 3}}, "staging"),
        ({"environment_types": ["staging"], "type_defaults": ["staging"]}, "type_defaults"),
        ({"type_defaults": {"staging": "3"}}, "staging"),
        ({"type": "choice", "default": "day"}, "choices"),
        ({"type": "choice", "default": "day", "choices": []}, "choices"),
        ({"type": "choice", "default": "day", "choices": ["day"]}, "choices"),
        ({"type": "choice", "default": "day", "choices": [("day", "")]}, "choices"),
        ({"type": "choice", "default": "day", "choices": [*DAYS, ("day", "Again")]}, "choices"),
        ({"type": "choice", "default": "month", "choices": DAYS}, "day, week"),
        ({"type": "choice", "default": "", "choices": DAYS}, "day, week"),
        ({"choices": DAYS}, "choices"),
        ({"type": "time", "default": "2:00"}, "02:00"),
        ({"type": "time", "default": "24:00"}, "02:00"),
        ({"type": "time", "default": ""}, "02:00"),
        ({"value": "3"}, "value"),
        ({"type": None}, "type"),
        ({"type_values": {"staging": "3"}}, "type_values"),
        ({"help": None}, "help"),
        ({"help": ""}, "help"),
        ({"help": "No full stop"}, "help"),
        ({"help": "Two\nlines."}, "help"),
        ({"help": " Space before."}, "help"),
        ({"help": "a" * 320 + "."}, "320"),
    ],
)
def test_a_declaration_that_cannot_work_is_refused(given, says):
    problem = Setting.declaration_error(declaration(**given)) or ""
    assert says in problem


def test_declarations_that_can_work_pass():
    for given in (
        {},
        {"help": "a" * 319 + "."},
        {"environment_types": TYPES, "type_defaults": {"production": "3"}},
        {"environment_types": ["production"], "levels": ["client"]},
        {"type": "choice", "default": "week", "choices": DAYS},
        {"type": "time", "default": "23:59"},
    ):
        assert Setting.declaration_error(declaration(**given)) is None, given


def test_a_setting_that_protects_shiso_has_one_value_for_every_type():
    """The declaration is refused; a row changed by hand does not count."""
    key = "base.session_idle_minutes"
    problem = Setting.declaration_error(declaration(key=key, environment_types=["staging"]))
    assert key in (problem or "")
    Setting.objects.filter(key=key).update(
        environment_types=["staging"], value="45", type_values={"staging": "9999"}
    )
    values.forget()
    assert values.settings_value(key) == 45


def test_a_time_and_a_choice_are_checked_before_they_are_stored():
    admin = make_admin()
    env = make_env()
    declare("sample.at", type="time", default="02:00", environment_types=[])
    declare("sample.every", type="choice", default="day", choices=DAYS, environment_types=[])
    for key, wrong in [
        ("sample.at", ["2:00", "02:60", "25:00", "02:00:00", "02:00\n", "٠٢:٠٠", "soon", ""]),
        ("sample.every", ["month", "Day", ""]),
    ]:
        for raw in wrong:
            with pytest.raises(ValueError, match="must be"):
                services.change(admin, Setting.objects.get(key=key), raw)
    services.change(admin, Setting.objects.get(key="sample.at"), "23:30")
    services.change(admin, Setting.objects.get(key="sample.every"), "week")
    assert values.settings_value("sample.at", env) == "23:30"
    assert values.settings_value("sample.every", env) == "week"


# ---- A declaration follows the release, a chosen value stays ------------------------------------


XML = """<odoo>
  <data noupdate="{noupdate}">
    <record id="configuration_setting_keep" model="configuration.Setting">
      <field name="key">sample.keep</field>
      {fields}
    </record>
  </data>
</odoo>
"""


def load(tmp_path: Any, noupdate: str = "0", **fields: Any) -> None:
    given = {"label": "Keep", "type": "int", "default": "7", "help": HELP, **fields}
    lines = "\n      ".join(
        f'<field name="{name}">{value}</field>'
        if isinstance(value, str)
        else f'<field name="{name}" eval="{value}"/>'
        for name, value in given.items()
        if value is not None
    )
    folder = tmp_path / uuid.uuid4().hex / "sample"
    (folder / "data").mkdir(parents=True)
    file = folder / "data" / "configuration_setting_data.xml"
    file.write_text(XML.format(noupdate=noupdate, fields=lines), encoding="utf-8")
    manifest = {"depends": ["base"], "data": ["data/configuration_setting_data.xml"]}
    module = SimpleNamespace(name="sample", path=folder, manifest=manifest, apps=())
    base = next(m for m in settings.SHISO_MODULES if m.name == "base")
    data_files.load_data([base, module])


def test_a_changed_declaration_reaches_an_installed_database_and_the_chosen_values_stay(tmp_path):
    load(tmp_path, noupdate="1")  # as every settings file was before
    assert ExternalId.objects.get(module="sample").noupdate
    Setting.objects.filter(key=KEY).update(value="9", type_values={"staging": "4"})
    load(
        tmp_path, label="Keep for", minimum=2, ceiling=50, section="sample",
        levels=["client"], environment_types=["staging"], default="8", help="Now explained.",
    )  # fmt: skip
    row = Setting.objects.get(key=KEY)
    assert (row.label, row.minimum, row.ceiling, row.default) == ("Keep for", 2, 50, "8")
    assert (row.section, row.levels) == ("sample", ["client"])
    assert (row.environment_types, row.help) == (["staging"], "Now explained.")
    assert (row.value, row.type_values) == ("9", {"staging": "4"})


def test_a_value_saved_while_the_file_is_loaded_is_not_overwritten(tmp_path):
    load(tmp_path)

    def saved_by_somebody_else(sender: Any, instance: Setting, **kwargs: Any) -> None:
        if instance.key == KEY:  # after the loader read the row, before it writes it
            Setting.objects.filter(key=KEY).update(value="9", type_values={"staging": "4"})

    pre_save.connect(saved_by_somebody_else, sender=Setting)
    try:
        load(tmp_path, label="Keep for")
    finally:
        pre_save.disconnect(saved_by_somebody_else, sender=Setting)
    row = Setting.objects.get(key=KEY)
    assert (row.label, row.value, row.type_values) == ("Keep for", "9", {"staging": "4"})


@pytest.mark.parametrize("bad", [None, "", "a" * 320 + ".", "Two\nlines."])
def test_a_setting_without_a_proper_help_text_is_not_loaded(tmp_path, bad):
    with pytest.raises(ImproperlyConfigured, match=f"configuration_setting_keep.*{KEY}.*help"):
        load(tmp_path, help=bad)
    assert not Setting.objects.filter(key=KEY).exists()


def test_every_settings_file_follows_the_release_and_every_setting_explains_itself():
    from base.configuration.declarations import declared

    kept = [
        f"{module.name}: {el.get('id')}"
        for module, el, noupdate in data_files.every_record()
        if el.get("model") == "configuration.Setting" and noupdate
    ]
    assert kept == []
    found = declared()
    assert set(found) == set(Setting.objects.values_list("key", flat=True))
    for key, setting in found.items():
        assert setting.pk is None and setting.help, key
        stored = Setting.objects.get(key=key)
        assert (stored.help, stored.label) == (setting.help, setting.label)
    assert len({setting.help for setting in found.values()}) == len(found)


# ---- The Configuration screen --------------------------------------------------------------------


def test_the_help_text_is_sent_with_the_setting():
    pk = Setting.objects.get(key="base.list_page_size").pk
    body = api_as(make_admin()).get(f"{LIST}{pk}").json()
    assert body["help"].startswith("How many rows a list shows at first")


def test_a_setting_with_a_section_is_not_on_configuration():
    api = api_as(make_admin())
    before = api.get(LIST).json()["count"]
    row = declare(label="Kept elsewhere", environment_types=[], levels=[])
    declare("sample.here", label="Kept here", section="", environment_types=[], levels=[])
    listed = api.get(LIST).json()
    assert listed["count"] == before + 1
    found = api.get(f"{LIST}?search=Kept").json()
    assert [r["key"] for r in found["results"]] == ["sample.here"]
    exported = api.get("/api/v1/exports/configuration.Setting")
    text = b"".join(exported.streaming_content).decode()  # type: ignore[attr-defined]
    assert "sample.here" in text and KEY not in text
    assert api.get(f"{LIST}{row.pk}").status_code == 404
    assert api.patch(f"{LIST}{row.pk}", {"value": "5"}, format="json").status_code == 404
    assert Setting.objects.get(key=KEY).value is None
