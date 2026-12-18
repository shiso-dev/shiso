from django.db import migrations

from base.accounts.migrations._key_renames import rename_columns

# View name -> {old node key: new node key}; the list part of fleet/tests/data/agents_renames.json
# (a test keeps them equal). Only list views matter here: only column choices are stored.
FLEET_AGENTS_RENAMES = {
    "hosts.list": {
        "client": "client_name",
        "state": "state_label",
        "heartbeat": "last_heartbeat",
        "resources": "resource_count",
    },
}


def forward(apps, schema_editor):
    rename_columns(apps, FLEET_AGENTS_RENAMES)


def backward(apps, schema_editor):
    rename_columns(apps, FLEET_AGENTS_RENAMES, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0022_proxy_invitation_service_account"),
    ]

    operations = [migrations.RunPython(forward, backward)]
