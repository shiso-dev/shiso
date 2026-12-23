"""The audit types of a failed job, `retention.prune_failed` and `schedule.command_failed`, are now
declared by `base`, where the runner of scheduled work is; before, `workflows` declared them. The
records keep their names; only the module part of the external IDs changes, so each row stays one.
Reversible.
"""

from django.db import migrations

NAMES = (
    "audit_auditeventtype_retention_prune_failed",
    "audit_auditeventtype_schedule_command_failed",
)


def move(apps, old, new):
    ExternalId = apps.get_model("accounts", "ExternalId")
    ExternalId.objects.filter(module=old, name__in=NAMES).update(module=new)


def forward(apps, schema_editor):
    move(apps, "workflows", "base")


def backward(apps, schema_editor):
    move(apps, "base", "workflows")


class Migration(migrations.Migration):
    dependencies = [("accounts", "0035_navigation_kind_from_the_modules")]

    operations = [migrations.RunPython(forward, backward)]
