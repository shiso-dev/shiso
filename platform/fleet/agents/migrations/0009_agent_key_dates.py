from typing import Any

import django.utils.timezone
from django.db import migrations, models


def from_enrolment(apps: Any, schema_editor: Any) -> None:
    """An agent from before has the key it enrolled with, as far as anybody knows."""
    apps.get_model("agents", "Agent").objects.update(key_set_at=models.F("created_at"))


class Migration(migrations.Migration):
    dependencies = [
        ("agents", "0008_host_waiting_label"),
    ]

    operations = [
        migrations.AddField(
            model_name="agent",
            name="key_set_at",
            field=models.DateTimeField(default=django.utils.timezone.now),
        ),
        migrations.AddField(
            model_name="agent",
            name="previous_public_key",
            field=models.CharField(blank=True, default="", max_length=44),
        ),
        migrations.AddField(
            model_name="agent",
            name="replaced_key_used_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(from_enrolment, migrations.RunPython.noop),
    ]
