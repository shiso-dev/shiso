"""The re-scan retention setting belongs to discovery (decision 0174, point 6): its key changes,
and a value an administrator chose stays."""

from django.db import migrations

OLD, NEW = "base.rescan_retention_days", "discovery.rescan_retention_days"
OLD_ID = "configuration_setting_rescan_retention_days"


def rename(apps, schema_editor):
    apps.get_model("configuration", "Setting").objects.filter(key=OLD).update(key=NEW)
    # discovery's data file attaches its own external id to the renamed row
    apps.get_model("accounts", "ExternalId").objects.filter(module="base", name=OLD_ID).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("configuration", "0002_setting_floor_ceiling_sensitive"),
        ("accounts", "0020_externalid"),
    ]
    operations = [migrations.RunPython(rename, migrations.RunPython.noop)]
