"""Decision 0178, point 1: the 15-month retention defaults reach an installed database.

Data files are `noupdate`, so a row an earlier release created keeps default 365 (and, for
operations, the suggested minimum 90). Where the administrator never chose a value, the default
becomes 455; a chosen value, even 365, is not touched.
"""

from django.db import migrations

# key -> suggested minimum; a frozen copy of the data files at this release
KEYS = {"base.audit_retention_days": 365, "fleet.operation_retention_days": 365}


def apply(apps, schema_editor):
    Setting = apps.get_model("configuration", "Setting")
    for key, minimum in KEYS.items():
        rows = Setting.objects.filter(key=key)
        rows.filter(default="365").update(default="455")
        rows.update(minimum=minimum)


class Migration(migrations.Migration):
    dependencies = [("configuration", "0004_hard_ranges_and_clamp")]
    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
