"""The sign-out limits move from the installation row into the settings store (decision 0174,
point 1). A value an administrator chose is copied; the hard bounds go with the columns."""

from django.db import migrations

# The same declaration as base/data/configuration_setting_data.xml, frozen here: the
# data file loads after migrate and never rewrites a row that exists (noupdate).
SETTINGS = (
    ("idle_timeout_minutes", "base.session_idle_minutes", "Sign out after inactivity (minutes)", 60, 5, 120),
    ("max_session_hours", "base.session_max_hours", "Longest sign-in (hours)", 12, 1, 24),
)


def copy_limits(apps, schema_editor):
    row = apps.get_model("tenancy", "PartnerInstallation").objects.first()
    setting = apps.get_model("configuration", "Setting")
    for column, key, label, default, low, high in SETTINGS:
        value = getattr(row, column, default) if row else default
        if value != default:
            setting.objects.update_or_create(
                key=key,
                defaults={
                    "label": label, "type": "int", "default": str(default), "minimum": low,
                    "maximum": high, "sensitive": True, "value": str(value),
                },
            )  # fmt: skip


class Migration(migrations.Migration):
    dependencies = [
        ("tenancy", "0005_client_contact_details"),
        ("configuration", "0003_rescan_key_moves_to_discovery"),
    ]
    operations = [
        migrations.RunPython(copy_limits, migrations.RunPython.noop),
        migrations.RemoveConstraint("partnerinstallation", "partnerinstallation_idle_minutes_5_120"),
        migrations.RemoveConstraint("partnerinstallation", "partnerinstallation_max_hours_1_24"),
        migrations.RemoveField("partnerinstallation", "idle_timeout_minutes"),
        migrations.RemoveField("partnerinstallation", "max_session_hours"),
    ]
