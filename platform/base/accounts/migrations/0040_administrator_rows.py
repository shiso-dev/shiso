"""The role Administrator has every permission at All, stored like any other role's: the rows that
are missing or lower are completed. An administrator could do everything already.

Going back leaves the rows: the old code did not read them for an administrator."""

from typing import Any

from django.db import migrations

from base.accounts import permission_files


def complete(apps: Any, schema_editor: Any) -> None:
    alias = schema_editor.connection.alias
    role = apps.get_model("accounts", "Role").objects.using(alias).filter(key="administrator")
    rows = apps.get_model("accounts", "RoleCapability").objects.using(alias)
    for pk in role.values_list("pk", flat=True):  # none on a new database: the data adds them
        for key in permission_files.catalogue().permissions:
            rows.update_or_create(role_id=pk, capability=key, defaults={"level": "all"})


class Migration(migrations.Migration):
    dependencies = [("accounts", "0039_grant_only_added")]

    operations = [migrations.RunPython(complete, migrations.RunPython.noop)]
