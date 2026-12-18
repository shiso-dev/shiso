from django.db import migrations

from base.accounts.migrations._key_renames import rename_columns

# View name -> {old node key: new node key}; the list part of discovery/tests/data/
# discovery_renames.json (a test keeps them equal). Only list views matter here: only column
# choices are stored.
DISCOVERY_RENAMES = {
    "resources.list": {"kind": "kind_label", "host": "host_name", "state": "state_label"},
    "discovery.list": {"kind": "kind_label", "host": "host_name", "isolation": "isolation_label"},
}


def forward(apps, schema_editor):
    rename_columns(apps, DISCOVERY_RENAMES)


def backward(apps, schema_editor):
    rename_columns(apps, DISCOVERY_RENAMES, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0027_rename_fleet_operations_keys"),
    ]

    operations = [migrations.RunPython(forward, backward)]
