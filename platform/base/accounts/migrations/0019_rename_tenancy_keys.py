from django.db import migrations

from base.accounts.migrations._key_renames import rename_columns

# View name -> {old node key: new node key}; the same table as base/tests/data/tenancy_renames.json
# (a test keeps them equal). Only list views matter here: only column choices are stored.
TENANCY_RENAMES = {
    "clients.list": {"projects": "project_count", "environments": "environment_count"},
    "projects.list": {"client": "client_name", "environments": "environment_count"},
    "environments.list": {"project": "project_name", "client": "client_name"},
}


def forward(apps, schema_editor):
    rename_columns(apps, TENANCY_RENAMES)


def backward(apps, schema_editor):
    rename_columns(apps, TENANCY_RENAMES, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0018_trusted_browser"),
    ]

    operations = [migrations.RunPython(forward, backward)]
