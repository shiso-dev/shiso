"""Alert emails go through the outgoing mail queue of `base`. The two retry settings now rule every
email and webhook and move to `base`: a value an administrator chose stays, and going back puts it
under the old key again. Deliveries waiting at the upgrade stay as they are and are handed to the
queue, with their count, at their next attempt."""

import django.db.models.deletion
from django.db import migrations, models

MOVED = (
    ("delivery_retry_minutes", "mail_retry_minutes"),
    ("delivery_max_attempts", "mail_max_attempts"),
)


def _move(apps, keys):
    """`keys`: (module, name) before and after. The data file of the new module attaches its own
    external id to the renamed row."""
    settings = apps.get_model("configuration", "Setting").objects
    ids = apps.get_model("accounts", "ExternalId").objects
    for (module, name), (new_module, new_name) in keys:
        old, new = settings.filter(key=f"{module}.{name}"), f"{new_module}.{new_name}"
        if not old.exists():
            continue
        # after going back, the data files have declared the new key again beside the old one
        settings.filter(key=new).delete()
        ids.filter(module=new_module, name=f"configuration_setting_{new_name}").delete()
        old.update(key=new)
        ids.filter(module=module, name=f"configuration_setting_{name}").delete()


def to_base(apps, schema_editor):
    _move(apps, [(("monitoring", old), ("base", new)) for old, new in MOVED])


def to_monitoring(apps, schema_editor):
    _move(apps, [(("base", new), ("monitoring", old)) for old, new in MOVED])


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0011_incident_worst"),
        ("mail_server", "0002_outgoingmail"),
        ("configuration", "0009_values_by_type_and_help"),
        ("accounts", "0037_role_permission_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="delivery",
            name="mail",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="mail_server.outgoingmail",
            ),
        ),
        migrations.RunPython(to_base, to_monitoring),
    ]
