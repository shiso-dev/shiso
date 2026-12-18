from django.db import migrations

from base.accounts.migrations._key_renames import rename_columns

# View name -> {old node key: new node key}; the list part of base/tests/data/accounts_renames.json
# (a test keeps them equal). Only list views matter here: only column choices are stored.
ACCOUNTS_RENAMES = {
    "people.list": {"name": "display_name"},
    "roles.list": {
        "discover": "discover_hosts_label",
        "adopt": "adopt_inventory_label",
        "add": "add_servers_label",
    },
}


def forward(apps, schema_editor):
    rename_columns(apps, ACCOUNTS_RENAMES)


def backward(apps, schema_editor):
    rename_columns(apps, ACCOUNTS_RENAMES, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0020_externalid"),
    ]

    operations = [migrations.RunPython(forward, backward)]
