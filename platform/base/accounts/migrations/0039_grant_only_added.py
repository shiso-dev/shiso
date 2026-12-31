"""The place "Only what they add" of an access line. A line without a place that is not an
administrator's reached nothing, so it is marked as such and still reaches nothing."""

from typing import Any

from django.db import migrations, models


def mark(apps: Any, schema_editor: Any) -> None:
    grants = apps.get_model("accounts", "Grant").objects.using(schema_editor.connection.alias)
    nowhere = grants.filter(client=None, project=None, environment=None)
    nowhere.exclude(role__key="administrator").update(only_added=True)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0038_alter_user_username")]

    operations = [
        migrations.AddField(
            model_name="grant",
            name="only_added",
            field=models.BooleanField(default=False),
        ),
        migrations.AddConstraint(
            model_name="grant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("only_added", False),
                    models.Q(
                        ("client__isnull", True),
                        ("environment__isnull", True),
                        ("project__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="grant_only_added_has_no_scope",
            ),
        ),
        migrations.RunPython(mark, migrations.RunPython.noop),
    ]
