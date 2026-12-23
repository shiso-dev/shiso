"""Decision 0228: finished operations are kept at least a year, on an installed database too.

Data files are `noupdate`, so the row an earlier release created keeps its floor of 1. A stored value
below the floor becomes the floor, with one `setting.changed` event, as in 0004.
"""

from django.db import migrations

from base.retention import KEEP_AT_LEAST_DAYS

KEY = "fleet.operation_retention_days"


def apply(apps, schema_editor):
    setting = apps.get_model("configuration", "Setting").objects.filter(key=KEY).first()
    if setting is None:
        return
    setting.floor = KEEP_AT_LEAST_DAYS
    old = setting.value
    if old is not None and old.isdigit() and int(old) < KEEP_AT_LEAST_DAYS:
        setting.value = str(KEEP_AT_LEAST_DAYS)
        apps.get_model("audit", "AuditEvent").objects.create(
            action="setting.changed",
            target_type="configuration.setting",
            target_id=str(setting.pk),
            detail={"key": KEY, "old": old, "new": setting.value},
        )
    setting.save(update_fields=["floor", "value"])


class Migration(migrations.Migration):
    dependencies = [("configuration", "0005_retention_defaults_455")]
    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
