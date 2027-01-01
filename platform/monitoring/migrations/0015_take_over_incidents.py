"""Whoever could acknowledge through a changed value of Receive alerts keeps it: that value is
copied, once, to Take over incidents. For every role but developer it counts also where it is
lower, so nobody gains the right; for developers, who get a default, only where it gives more.

Going back leaves the new rows: the old code does not read them."""

from typing import Any

from django.db import migrations

OLD, NEW = "receive_alerts", "take_over_incidents"
ORDER = {"none": 0, "assigned": 1, "all": 2}
# The roles that could acknowledge through Receive alerts: their value counts both ways.
BOTH_WAYS = ("operations", "administrator", "functional_consultant")
# What the new permission's data file gives the others.
DEFAULTS = {"developer": "assigned"}
NOTE = "Copied from Receive alerts"


def copy(apps: Any, schema_editor: Any) -> None:
    alias = schema_editor.connection.alias
    roles = apps.get_model("accounts", "RoleCapability").objects.using(alias)
    people = apps.get_model("accounts", "PersonCapability").objects.using(alias)
    grants = apps.get_model("accounts", "Grant").objects.using(alias)
    for row in roles.filter(capability=OLD).select_related("role"):
        level = row.level
        if row.role.key not in BOTH_WAYS:
            level = max(level, DEFAULTS.get(row.role.key, "none"), key=ORDER.__getitem__)
        roles.get_or_create(
            role_id=row.role_id, capability=NEW, defaults={"level": level, "note": NOTE}
        )
    for row in people.filter(capability=OLD):
        held = set(grants.filter(user_id=row.user_id).values_list("role_id", "role__key"))
        if not any(key in BOTH_WAYS for _, key in held):
            given = roles.filter(capability=NEW, role_id__in=[pk for pk, _ in held])
            best = max((ORDER[r.level] for r in given), default=0)
            if ORDER[row.level] <= best:
                continue
        people.get_or_create(user_id=row.user_id, capability=NEW, defaults={"level": row.level})


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0039_grant_only_added"),
        ("monitoring", "0014_alter_alertmute_alertmute_user_environment_uniq_and_more"),
    ]

    operations = [migrations.RunPython(copy, migrations.RunPython.noop)]
