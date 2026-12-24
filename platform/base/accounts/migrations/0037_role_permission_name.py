from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0036_move_schedule_audit_types_to_base"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="rolecapability",
            options={
                "verbose_name": "role permission",
                "verbose_name_plural": "role permissions",
            },
        ),
    ]
