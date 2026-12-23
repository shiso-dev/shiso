"""Hard limits for two settings that cannot work outside them, on an installed database too.

- A server's clock is compared by the minute, so below 60 seconds a right clock is reported.
- An agent asks for a task every few seconds, so one that lives less than a minute can end before
  it starts; SHISO waits about four and a half hours for a task, so it may live for four.

Data files are `noupdate`, so rows that exist keep their old limits. A stored value outside the new
ones becomes the nearest allowed one, with one `setting.changed` event, as in 0004.
"""

from django.db import migrations

# key -> floor, ceiling, suggested minimum
LIMITS = {
    "monitoring.clock_skew_seconds": (60, 86_400, 60),
    "fleet.task_ttl_seconds": (60, 14_400, 120),
}


def apply(apps, schema_editor):
    for setting in apps.get_model("configuration", "Setting").objects.filter(key__in=LIMITS):
        setting.floor, setting.ceiling, setting.minimum = LIMITS[setting.key]
        old = setting.value
        try:
            number = int(old)
        except (TypeError, ValueError):  # none chosen, or no number: the default counts
            number = setting.floor
        if not setting.floor <= number <= setting.ceiling:
            setting.value = str(min(max(number, setting.floor), setting.ceiling))
            apps.get_model("audit", "AuditEvent").objects.create(
                action="setting.changed",
                target_type="configuration.setting",
                target_id=str(setting.pk),
                detail={"key": setting.key, "old": old, "new": setting.value},
            )
        setting.save(update_fields=["floor", "ceiling", "minimum", "value"])


class Migration(migrations.Migration):
    dependencies = [("configuration", "0007_own_values_by_level")]
    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
