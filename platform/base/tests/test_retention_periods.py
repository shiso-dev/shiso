"""P-RET, decisions 0176 point 4, 0178 and 0179: the retention settings and the audit prune.

Written against the setting keys as they are after the Settings packet merges
(`discovery.rescan_retention_days`, a hard `floor` column on a setting)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.management import call_command
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import settings_value
from base.tests.authority_helpers import make_user

pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parents[3]
PLATFORM = ROOT / "platform"


def event(days: float, *, system: bool = False, **fields) -> AuditEvent:
    return AuditEvent.objects.create(
        occurred_at=timezone.now() - timedelta(days=days),
        action="test.old",
        actor=system_actor() if system else make_user(f"p{AuditEvent.objects.count()}"),
        **fields,
    )


def alive(row: AuditEvent) -> bool:
    return AuditEvent.objects.filter(pk=row.pk).exists()


# ---- 0178 point 1: 15 months by default, 365 days as the suggested minimum; 0179: a hard floor


@pytest.mark.parametrize("key", ["base.audit_retention_days", "fleet.operation_retention_days"])
def test_people_audit_and_operations_default_to_fifteen_months(key):
    row = Setting.objects.get(key=key)
    assert (row.default, row.minimum) == ("455", 365)
    assert settings_value(key) == 455


def test_audit_retention_below_a_year_is_refused_and_a_year_is_allowed():
    row = Setting.objects.get(key="base.audit_retention_days")
    assert row.floor == 365
    with pytest.raises(ValueError, match="at least"):
        services.change(make_user("admin1"), row, "364")
    services.change(make_user("admin2"), row, "365")
    assert settings_value("base.audit_retention_days") == 365


def test_the_rescan_key_lives_in_discovery():
    keys = set(Setting.objects.values_list("key", flat=True))
    assert "discovery.rescan_retention_days" in keys and "base.rescan_retention_days" not in keys


# ---- 0176 point 4: routine machine rows have their own, shorter period ----


def test_the_machine_audit_period_is_a_base_setting_of_thirty_days_in_seven_to_a_year():
    row = Setting.objects.get(key="base.system_audit_retention_days")
    assert (row.type, row.default, row.minimum, row.maximum) == ("int", "30", 7, 365)
    assert settings_value("base.system_audit_retention_days") == 30
    declared = (PLATFORM / "base" / "data").glob("*.xml")
    assert any("base.system_audit_retention_days" in p.read_text("utf-8") for p in declared)


def test_a_routine_system_row_goes_after_thirty_days_and_a_persons_row_is_kept_a_year():
    machine_old, machine_young = event(31, system=True), event(29, system=True)
    person_old, person_young = event(400), event(300)

    call_command("prune", "prune_audit_events")

    assert not alive(machine_old) and alive(machine_young)
    assert alive(person_old), "a person's event is kept 455 days by default"
    assert alive(person_young)


def test_a_person_event_goes_after_the_audit_period():
    gone, kept = event(456), event(454)
    call_command("prune", "prune_audit_events")
    assert not alive(gone) and alive(kept)


def test_the_machine_period_follows_its_setting():
    services.change(
        make_user("admin3"), Setting.objects.get(key="base.system_audit_retention_days"), "7"
    )
    gone, kept = event(8, system=True), event(6, system=True)
    call_command("prune", "prune_audit_events")
    assert not alive(gone) and alive(kept)


def test_a_failure_by_the_system_keeps_the_long_period():
    """0176 point 4: a failed prune or rescan is an event people must see."""
    failed = event(40, system=True, outcome=AuditEvent.Outcome.FAILED)
    call_command("prune", "prune_audit_events")
    assert alive(failed)


def test_dry_run_counts_the_machine_rows_too_and_deletes_none(capsys):
    row = event(31, system=True)
    call_command("prune", "prune_audit_events", "--dry-run")
    assert alive(row)
    assert "would delete" in capsys.readouterr().out


# ---- the secret-name guard, and the documentation ----


def test_the_secret_name_guard_skips_exact_keys_not_every_retention_key():
    """`base.token_retention_days` is no secret, but a skip of every `*_retention_days` key would
    also hide a future one that is."""
    text = (PLATFORM / "base" / "tests" / "test_configuration_settings.py").read_text("utf-8")
    assert not re.search(r"endswith\(\s*[\"']_retention_days[\"']", text)
    assert "base.token_retention_days" in text  # the one exception, named


def test_base_readme_documents_the_retention_settings():
    readme = (PLATFORM / "base" / "README.md").read_text("utf-8")
    for key in (
        "base.token_retention_days",
        "base.audit_retention_days",
        "base.system_audit_retention_days",
    ):
        assert key in readme, f"base/README.md does not document {key}"
    assert "prune_expired_rows" in readme


def test_the_production_docs_declare_the_temporal_namespace_retention():
    """0178 point 6: workflow history has a declared retention in every deployment, not only in
    the dev compose (`--retention 3d`)."""
    docs = [ROOT / "README.md", *(ROOT / "docs").glob("*.md"), *(ROOT / "deploy").glob("*.md")]
    paragraphs = [
        p
        for path in docs
        if "dev" not in path.parts
        for p in re.split(r"\n\s*\n", path.read_text("utf-8"))
    ]
    assert any(
        re.search(r"namespace", p, re.I) and re.search(r"retention", p, re.I) and "Temporal" in p
        for p in paragraphs
    ), "no production document declares the Temporal namespace retention"
