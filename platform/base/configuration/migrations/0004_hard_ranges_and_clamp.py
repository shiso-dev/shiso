"""Decision 0187, point 4: the hard ranges reach an installed database.

Data files are `noupdate`, so rows that already exist keep their old floor and ceiling. This sets
them, then clamps every stored value outside them (one `setting.changed` event each, with the key,
the old and the new value) and puts the administrator role back into the two-step role list.
"""

from django.db import migrations

DAYS, HOURS, MINUTES, YEAR_SECONDS, COUNT = 36_500, 876_000, 52_560_000, 31_536_000, 1_000_000
# key -> (floor, ceiling); a frozen copy of the data files at this release
RANGES = {
    "base.session_idle_minutes": (1, MINUTES), "base.session_max_hours": (1, HOURS),
    "base.mfa_trust_days": (1, DAYS), "base.password_min_length": (8, 128),
    "base.login_failed_attempts": (1, 100), "base.login_failed_window_seconds": (1, YEAR_SECONDS),
    "base.invite_link_hours": (1, HOURS), "base.api_token_default_days": (1, DAYS),
    "base.api_token_max_days": (1, DAYS), "base.search_rate_per_minute": (1, COUNT),
    "base.list_page_size": (1, 100), "base.export_row_limit": (1, COUNT),
    "base.audit_retention_days": (365, DAYS), "base.error_retention_days": (1, DAYS),
    "base.token_retention_days": (1, DAYS), "fleet.operation_retention_days": (1, DAYS),
    "fleet.task_output_retention_days": (1, DAYS), "fleet.agent_stale_seconds": (31, YEAR_SECONDS),
    "fleet.task_ttl_seconds": (1, 86_400), "fleet.sample_interval_seconds": (60, 3_600),
    "fleet.enrollment_link_minutes": (1, MINUTES), "fleet.approval_valid_hours": (1, HOURS),
    "fleet.max_targets_per_operation": (1, COUNT), "discovery.rescan_retention_days": (1, DAYS),
    "discovery.rescan_interval_minutes": (1, MINUTES),
}  # fmt: skip
ROLES = "base.mfa_required_roles"


def audit(apps, setting, old: str, new: str) -> None:
    apps.get_model("audit", "AuditEvent").objects.create(
        action="setting.changed",
        target_type="configuration.setting",
        target_id=str(setting.pk),
        detail={"key": setting.key, "old": old, "new": new},
    )


def clamp(setting, floor: int, ceiling: int):
    """The stored whole number inside its hard range, or None when it already is (or is no number)."""
    try:
        number = int(setting.value)
    except (TypeError, ValueError):
        return None
    return str(min(max(number, floor), ceiling)) if not floor <= number <= ceiling else None


def apply(apps, schema_editor):
    Setting = apps.get_model("configuration", "Setting")
    for key, (floor, ceiling) in RANGES.items():
        setting = Setting.objects.filter(key=key).first()
        if setting is None:
            continue
        setting.floor, setting.ceiling = floor, ceiling
        old, new = setting.value, clamp(setting, floor, ceiling)
        if new is not None:
            setting.value = new
            audit(apps, setting, old, new)
        setting.save(update_fields=["floor", "ceiling", "value"])
    roles = Setting.objects.filter(key=ROLES).first()
    if roles is not None and roles.value is not None:
        named = [r.strip() for r in roles.value.split(",") if r.strip()]
        if "administrator" not in named:
            new = ",".join(["administrator", *named])
            audit(apps, roles, roles.value, new)
            roles.value = new
            roles.save(update_fields=["value"])


class Migration(migrations.Migration):
    dependencies = [
        ("configuration", "0003_rescan_key_moves_to_discovery"),
        # tenancy.0006 creates the two session rows; the ranges below must reach them
        ("tenancy", "0006_session_limits_move_to_settings"),
        ("audit", "0003_audit_event_type"),
    ]
    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
