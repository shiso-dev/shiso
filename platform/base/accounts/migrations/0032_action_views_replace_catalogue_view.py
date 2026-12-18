from django.db import migrations, models

# The only two card actions before the per-action choice existed.
CARD_ACTIONS = ("/projects", "/hosts")


def global_to_actions(apps, schema_editor):
    rows = apps.get_model("accounts", "InterfacePreference").objects
    for row in rows.filter(catalogue_view="list"):
        row.action_views = {route: "list" for route in CARD_ACTIONS}
        row.save(update_fields=["action_views"])


def actions_to_global(apps, schema_editor):
    rows = apps.get_model("accounts", "InterfacePreference").objects
    for row in rows.all():
        if any(row.action_views.get(route) == "list" for route in CARD_ACTIONS):
            row.catalogue_view = "list"
            row.save(update_fields=["catalogue_view"])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0031_move_view_logs_external_ids'),
    ]

    operations = [
        migrations.AddField(
            model_name='interfacepreference',
            name='action_views',
            field=models.JSONField(default=dict),
        ),
        migrations.RunPython(global_to_actions, actions_to_global),
        migrations.RemoveField(
            model_name='interfacepreference',
            name='catalogue_view',
        ),
    ]
