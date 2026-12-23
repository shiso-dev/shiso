"""Every class A setting of the hard-coded values inventory (section 1 and 4) is declared in data
by the module that owns it, and nothing else still carries its value
(decisions 0171, 0173, 0174)."""

import re
from pathlib import Path

import pytest
from django.core.management import call_command

from base.configuration import values
from base.configuration.models import Setting
from base.configuration.values import settings_value
from base.scheduling import prune_jobs

pytestmark = pytest.mark.django_db
PLATFORM = Path(__file__).resolve().parents[1]
ROOT = PLATFORM.parent

# key, type, default, suggested minimum, suggested maximum, security-sensitive
# (the owning module is the key's prefix)
INVENTORY = [
    ("base.session_idle_minutes", "int", "60", 5, 120, True),
    ("base.session_max_hours", "int", "12", 1, 24, True),
    ("base.mfa_trust_enabled", "bool", "true", None, None, True),
    ("base.mfa_trust_days", "int", "30", 1, 90, True),
    ("base.mfa_required_roles", "text", "administrator", None, None, True),
    ("base.password_min_length", "int", "8", 8, 64, True),
    ("base.login_failed_attempts", "int", "5", 3, 20, True),
    ("base.login_failed_window_seconds", "int", "300", 60, 3600, True),
    ("base.invite_link_hours", "int", "72", 24, 168, True),
    ("base.api_token_default_days", "int", "90", 30, 365, True),
    ("base.api_token_max_days", "int", "365", 30, 730, True),
    ("base.search_rate_per_minute", "int", "60", 30, 600, False),
    ("base.list_page_size", "int", "25", 10, 100, False),
    ("base.export_row_limit", "int", "10000", 1000, 100000, False),
    ("base.audit_retention_days", "int", "455", 365, 3650, True),
    ("base.error_retention_days", "int", "30", 1, 3650, False),
    ("fleet.operation_retention_days", "int", "455", 365, 3650, False),
    ("fleet.task_output_retention_days", "int", "90", 30, 365, False),
    ("discovery.rescan_retention_days", "int", "30", 1, 3650, False),
    ("fleet.agent_stale_seconds", "int", "90", 60, 600, False),
    ("fleet.task_ttl_seconds", "int", "600", 120, 3600, False),
    ("fleet.sample_interval_seconds", "int", "60", 60, 600, False),
    ("fleet.enrollment_link_minutes", "int", "30", 10, 1440, True),
    ("fleet.approval_valid_hours", "int", "24", 1, 168, True),
    ("fleet.max_targets_per_operation", "int", "100", 10, 500, False),
    ("discovery.rescan_interval_minutes", "int", "15", 5, 60, False),
]


def source_files(*roots: str, suffixes=(".py",)):
    """Product files only: no tests, migrations or generated files."""
    for root in roots:
        for path in (ROOT / root).rglob("*"):
            parts = set(path.parts)
            if (
                path.suffix in suffixes
                and path.is_file()
                and not parts & {"tests", "migrations", "node_modules", "dist", "__pycache__"}
                and not re.search(r"(^test_|_test\.|\.test\.|_helpers\.py$|conftest)", path.name)
            ):
                yield path


@pytest.mark.parametrize(("key", "kind", "default", "low", "high", "sensitive"), INVENTORY)
def test_every_class_a_setting_is_declared_with_default_and_suggested_range(
    key, kind, default, low, high, sensitive
):
    row = Setting.objects.get(key=key)
    assert (row.type, row.default, row.minimum, row.maximum) == (kind, default, low, high)
    assert row.sensitive is sensitive
    assert row.label and settings_value(key) is not None


@pytest.mark.parametrize(("key", "kind", "default", "low", "high", "sensitive"), INVENTORY)
def test_the_owning_module_declares_it_in_its_own_data(key, kind, default, low, high, sensitive):
    module = key.split(".")[0]
    declared = [
        path
        for path in (PLATFORM / module / "data").glob("*.xml")
        if f'<field name="key">{key}</field>' in path.read_text(encoding="utf-8")
    ]
    assert len(declared) == 1, f"{key} must be declared once, in platform/{module}/data"


def test_the_rescan_key_moved_from_base_to_discovery():
    assert not Setting.objects.filter(key="base.rescan_retention_days").exists()
    for path in source_files("platform", suffixes=(".py", ".xml")):
        assert "base.rescan_retention_days" not in path.read_text(encoding="utf-8"), path


@pytest.mark.parametrize("key", [row[0] for row in INVENTORY])
def test_a_reader_in_the_owning_module_uses_settings_value(key):
    module = key.split(".")[0]
    readers = [
        p
        for p in (
            *source_files(f"platform/{module}"),
            *source_files("platform/shiso"),
        )  # the project package reads base keys too
        if re.search(rf"settings_value\(\s*[\"']{re.escape(key)}[\"']", p.read_text("utf-8"))
        or (f'"{key}"' in p.read_text("utf-8") and "settings_value" in p.read_text("utf-8"))
    ]
    # a keep period is read by `manage.py prune`, by the name its module declares
    declared = [j for j in prune_jobs() if j.run and j.days == key and j.owner_module == module]
    assert readers or declared, f"nothing in {module} reads {key} through settings_value"


@pytest.mark.parametrize("job", [j for j in prune_jobs() if j.days], ids=lambda j: j.command)
def test_a_prune_takes_its_period_from_the_setting_it_declares(job, capsys):
    Setting.objects.filter(key=job.days).update(value="433")
    values.forget()
    call_command("prune", job.command, "--dry-run")
    assert "(older than 433 days)" in capsys.readouterr().out


# Names that held a moved value: environment variables, Django settings, constants, fields.
GONE = [
    r"SHISO_MFA_REQUIRED_ROLES", r"SHISO_AUDIT_RETENTION_DAYS", r"SHISO_OPERATION_RETENTION_DAYS",
    r"SHISO_TASK_OUTPUT_RETENTION_DAYS", r"SHISO_AGENT_STALE_SECONDS",
    r"SHISO_AGENT_TASK_TTL_SECONDS", r"SHISO_SAMPLE_INTERVAL_SECONDS", r"MFA_TRUST_COOKIE_AGE",
    r"MFA_TRUST_ENABLED", r"INVITE_TOKEN_LIFETIME", r"API_TOKEN_DEFAULT_LIFETIME",
    r"API_TOKEN_MAX_LIFETIME", r"ENROLLMENT_TOKEN_LIFETIME", r"APPROVAL_LIFETIME",
    r"MAX_TARGETS", r"ROW_LIMIT", r"SLOT_SECONDS", r"STALE_AFTER", r"IDLE_MINUTES", r"MAX_HOURS",
    r"DEFAULT_PAGE_SIZE", r"idle_timeout_minutes", r"max_session_hours",
    r"page_size\s*=\s*25\b",
]  # fmt: skip


def test_the_plain_django_length_validator_is_replaced_by_the_settings_reader():
    from django.conf import settings

    names = [v["NAME"] for v in settings.AUTH_PASSWORD_VALIDATORS]
    assert "django.contrib.auth.password_validation.MinimumLengthValidator" not in names


@pytest.mark.parametrize("pattern", GONE)
def test_no_product_file_still_holds_a_moved_value(pattern):
    hits = [
        f"{p.relative_to(ROOT)}:{n}"
        for p in source_files(
            "platform",
            "web/src",
            "deploy",
            suffixes=(".py", ".ts", ".tsx", ".yaml", ".yml", ".env", ".example"),
        )
        for n, line in enumerate(p.read_text("utf-8", errors="ignore").splitlines(), 1)
        if re.search(pattern, line)
    ]
    assert hits == []


def test_the_env_example_and_docs_no_longer_list_the_moved_variables():
    names = [r for r in GONE if r.startswith("SHISO_")]
    env_files = [*ROOT.glob("deploy/**/*.env*"), *ROOT.glob("deploy/**/*.example")]
    for path in [*env_files, ROOT / "README.md"]:
        if path.is_file():
            text = path.read_text("utf-8", errors="ignore")
            assert [n for n in names if re.search(n, text)] == [], path
