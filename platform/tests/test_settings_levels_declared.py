"""Declaring a setting that can have values of its own lower down: what the loader refuses, and
that nothing changed for the settings that were there before."""

from types import SimpleNamespace
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Q

from base.configuration import values
from base.configuration.models import Setting
from base.tenancy.models import Environment
from base.tests.m02_world import ensure_roles
from base.view_engine import data_files

KEY = "sample.memory_mb"
BEFORE = [("configuration", "0006_operations_kept_a_year")]
# Moved to another module since then, with the value.
MOVED = {
    "monitoring.delivery_retry_minutes": "base.mail_retry_minutes",
    "monitoring.delivery_max_attempts": "base.mail_max_attempts",
}


@pytest.fixture(autouse=True)
def _fresh_cache():
    values.forget()
    yield
    values.forget()


def declaration(**given: Any) -> dict[str, Any]:
    fields = {
        "key": KEY, "type": "int", "default": "1", "section": "sample", "help": "Memory.", **given,
    }  # fmt: skip
    return {name: value for name, value in fields.items() if value is not None}


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"levels": ["team"]}, "team"),
        ({"levels": ["client", "Client"]}, "Client"),
        ({"levels": ["client", None]}, "None"),
        ({"levels": [["client"]]}, "client"),
        ({"levels": "client"}, "list"),
        ({"levels": {"client": True}}, "list"),
        ({"levels": ["client", "project", "client"]}, "twice"),
        ({"levels": ["client"], "section": None}, "section"),
        ({"levels": ["client"], "section": ""}, "section"),
        ({"levels": ["server"], "section": None}, "section"),
        ({"levels": ["client", "server"]}, KEY),  # no module says which server
        ({"levels": ["environment", "server"]}, KEY),
    ],
)
def test_a_declaration_that_cannot_work_is_refused(given, says):
    assert says in (Setting.declaration_error(declaration(**given)) or "")


def test_a_level_on_a_setting_that_protects_shiso_is_refused():
    from base.configurable import PROTECTS_SHISO

    assert PROTECTS_SHISO == {
        # sign-in
        "base.session_idle_minutes", "base.session_max_hours", "base.mfa_trust_enabled",
        "base.mfa_trust_days", "base.mfa_required_roles", "base.password_min_length",
        "base.password_leak_check",
        "base.login_failed_attempts", "base.login_failed_window_seconds",
        "base.invite_link_hours", "base.api_token_default_days", "base.api_token_max_days",
        "fleet.enrollment_link_minutes",
        # approval, and the record of who did what
        "fleet.approval_valid_hours", "fleet.approver_must_differ", "base.audit_retention_days",
        "base.system_audit_retention_days", "fleet.operation_retention_days",
        # SHISO's own server
        "base.search_rate_per_minute", "base.export_row_limit",
        # the backups on a shared storage
        "base.unchangeable_unseen_days",
    }  # fmt: skip
    for key in PROTECTS_SHISO:
        for level in ("client", "project", "environment", "server"):
            problem = Setting.declaration_error(declaration(key=key, levels=[level]))
            assert key in (problem or ""), (key, level)


@pytest.mark.django_db
def test_every_security_setting_of_today_is_one_of_them_and_they_all_exist():
    from base.configurable import PROTECTS_SHISO

    keys = set(Setting.objects.values_list("key", flat=True))
    assert keys >= PROTECTS_SHISO
    security = set(Setting.objects.filter(sensitive=True).values_list("key", flat=True))
    assert security <= PROTECTS_SHISO


def test_declarations_that_can_work_pass(monkeypatch):
    for levels in ([], ["server"], ["client"], ["client", "project", "environment"]):
        assert Setting.declaration_error(declaration(levels=levels)) is None
    assert Setting.declaration_error(declaration(section=None)) is None
    servers = {KEY: lambda environment: None}
    monkeypatch.setattr(Environment, "setting_servers", classmethod(lambda cls: servers))
    levels = ["client", "project", "environment", "server"]
    assert Setting.declaration_error(declaration(levels=levels)) is None
    other = Setting.declaration_error(declaration(key="sample.other", levels=levels))
    assert "sample.other" in (other or "")  # a lookup counts for its own key only


XML = """<odoo><data noupdate="1">
  <record id="configuration_setting_memory_mb" model="configuration.Setting">
    <field name="key">sample.memory_mb</field>
    <field name="label">Memory (MB)</field>
    <field name="type">int</field>
    <field name="default">2048</field>
    <field name="help">How much memory it may use.</field>
    <field name="section">sample</field>
    <field name="heading">Server</field>
    <field name="sequence">30</field>
    <field name="levels" eval="{levels}"/>
  </record>
</data></odoo>
"""


def load(tmp_path, levels: str) -> None:
    folder = tmp_path / "sample"
    (folder / "data").mkdir(parents=True, exist_ok=True)
    (folder / "data" / "configuration_setting_data.xml").write_text(XML.replace("{levels}", levels))
    manifest = {"depends": ["base"], "data": ["data/configuration_setting_data.xml"]}
    module = SimpleNamespace(name="sample", path=folder, manifest=manifest, apps=())
    from django.conf import settings

    base = next(m for m in settings.SHISO_MODULES if m.name == "base")
    data_files.load_data([base, module])


@pytest.mark.django_db
def test_a_data_file_declares_section_heading_order_and_levels(tmp_path):
    load(tmp_path, "['client', 'environment']")
    row = Setting.objects.get(key=KEY)
    assert (row.section, row.heading, row.sequence) == ("sample", "Server", 30)
    assert row.levels == ["client", "environment"]


@pytest.mark.django_db
def test_the_loader_refuses_a_bad_level_and_names_file_and_setting(tmp_path):
    with pytest.raises(ImproperlyConfigured, match="configuration_setting_memory_mb.*team"):
        load(tmp_path, "['team']")
    assert not Setting.objects.filter(key=KEY).exists()


@pytest.mark.django_db
def test_no_setting_that_was_there_before_has_a_level_or_a_section():
    # declared with a section from their first day
    newer = Q(key__startswith="source.") | Q(key__startswith="backup.")
    newer |= Q(key__startswith="deploy.")
    times = ["base.session_idle_minutes", "base.session_max_hours"]  # they stand on Security
    rows = Setting.objects.exclude(newer).exclude(section="", heading="", levels=[])
    assert list(rows.exclude(key__in=times).values_list("key", flat=True)) == []
    moved = Setting.objects.filter(key__in=times).values_list("section", "heading", "levels")
    assert list(moved) == [("security", "", [])] * 2
    assert Setting.objects.count() >= 38


def another(kind: str, floor: int, ceiling: int | None, default: str, choices: list[Any]) -> str:
    """A value a person could have chosen, other than the default."""
    if kind == "choice":
        return str(next(value for value, _ in choices if value != default))
    if kind == "bool":
        return "false" if default == "true" else "true"
    if kind == "text":
        return f"{default},5" if default[:1].isdigit() else f"{default},developer"
    return str(ceiling if ceiling is not None and str(ceiling) != default else floor + 1)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("chosen", [False, True], ids=["unset", "set"])
def test_every_setting_reads_the_same_before_and_after_the_upgrade(chosen):
    ensure_roles()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    before: dict[str, Any] = {}
    # going back drops the column of the choices; a real upgrade reads them from the data files
    choices = dict(Setting.objects.values_list("key", "choices"))
    try:
        MigrationExecutor(connection).migrate(BEFORE)
        old = MigrationExecutor(connection).loader.project_state(BEFORE).apps
        assert "levels" not in {
            f.name for f in old.get_model("configuration", "Setting")._meta.fields
        }
        for row in old.get_model("configuration", "Setting").objects.all():
            if chosen:
                row.value = another(
                    row.type, row.floor, row.ceiling, row.default, choices.get(row.key, [])
                )
                row.save()
            raw = row.default if row.value is None else row.value
            limits = Setting(
                type=row.type,
                floor=row.floor,
                ceiling=row.ceiling,
                choices=choices.get(row.key, []),
            )
            before[row.key] = limits.parse(raw)
    finally:
        MigrationExecutor(connection).migrate(leaves)
        for key, offered in choices.items():
            Setting.objects.filter(key=key).update(choices=offered)
        values.forget()
    assert len(before) >= 38
    # the one choice that an upgrade takes back: two-step sign-in is for every person (0181)
    before["base.mfa_required_roles"] = "everyone"
    assert {key: values.settings_value(MOVED.get(key, key)) for key in before} == before
