from django.db import migrations

from base.accounts.migrations._key_renames import rename_columns

# View name -> {old node key: new node key}; the list part of fleet/tests/data/operations_renames.json
# (a test keeps them equal). Only list views matter here: only column choices are stored.
FLEET_OPERATIONS_RENAMES = {
    "operations.list": {"created": "created_at"},
}


def forward(apps, schema_editor):
    rename_columns(apps, FLEET_OPERATIONS_RENAMES)


def backward(apps, schema_editor):
    rename_columns(apps, FLEET_OPERATIONS_RENAMES, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0026_permission_keys_from_module_files"),
    ]

    operations = [migrations.RunPython(forward, backward)]
