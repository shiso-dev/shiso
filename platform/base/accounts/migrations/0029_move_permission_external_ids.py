"""Default levels of three permissions now ship with the module that reads them (decision 0167).

The records keep their names; only the module part of their external ID changes, from `base` to
`discovery` or `fleet`. Stored grants are rows of `RoleCapability` and are not touched.
"""

from django.db import migrations

ROLES = ("administrator", "developer", "operations", "functional_consultant")
OWNERS = {"discover_hosts": "discovery", "adopt_inventory": "discovery", "add_servers": "fleet"}
# record name -> the module that now declares it
MOVED = {f"accounts_rolecapability_{r}_{k}": m for k, m in OWNERS.items() for r in ROLES}


def move(apps, reverse):
    ExternalId = apps.get_model("accounts", "ExternalId")
    for name, module in MOVED.items():
        old, new = ("base", module) if not reverse else (module, "base")
        ExternalId.objects.filter(module=old, name=name).update(module=new)


def forward(apps, schema_editor):
    move(apps, reverse=False)


def backward(apps, schema_editor):
    move(apps, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0028_rename_discovery_keys"),
    ]

    operations = [migrations.RunPython(forward, backward)]
