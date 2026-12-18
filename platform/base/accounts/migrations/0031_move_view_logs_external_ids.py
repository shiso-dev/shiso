"""The default levels of `view_logs` now ship with the `monitoring` module (decision 0170).

The records keep their names; only the module part of their external ID changes, from `base` to
`monitoring`. Stored grants are rows of `RoleCapability` and are not touched. Reversible.
"""

from django.db import migrations

ROLES = ("administrator", "developer", "operations", "functional_consultant")
# record name -> the module that now declares it
MOVED = {f"accounts_rolecapability_{r}_view_logs": "monitoring" for r in ROLES}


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
        ("accounts", "0030_levels_from_records"),
    ]

    operations = [migrations.RunPython(forward, backward)]
