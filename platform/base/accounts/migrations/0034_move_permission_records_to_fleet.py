"""`discover_hosts` and `view_logs` are now declared by `fleet`, which reads the hosts and logs
(P6, audit R1): `discovery` and `monitoring` depend on fleet, never the reverse.

The records keep their names; only the module part of their external ID changes, from
`discovery` or `monitoring` to `fleet`, for the permission and its default role levels.
Stored grants are not touched. Reversible.
"""

from django.db import migrations

# record name -> the module that declared it before
ROLES = ("administrator", "developer", "operations", "functional_consultant")
MOVED = {
    "shiso_permission_discover_hosts": "discovery",
    "shiso_permission_view_logs": "monitoring",
    **{f"accounts_rolecapability_{r}_discover_hosts": "discovery" for r in ROLES},
    **{f"accounts_rolecapability_{r}_view_logs": "monitoring" for r in ROLES},
}


def move(apps, reverse):
    ExternalId = apps.get_model("accounts", "ExternalId")
    for name, old in MOVED.items():
        a, b = ("fleet", old) if reverse else (old, "fleet")
        ExternalId.objects.filter(module=a, name=name).update(module=b)


def forward(apps, schema_editor):
    move(apps, reverse=False)


def backward(apps, schema_editor):
    move(apps, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0033_idempotency_own_key"),
    ]

    operations = [migrations.RunPython(forward, backward)]
