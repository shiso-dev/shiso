"""Decision 0181, point 1: two-step sign-in for every person, on an installed database too.

Data files are `noupdate`, so the row an earlier release created keeps its default and texts. A
value somebody typed becomes the default as well (the owner decided "every person"), with one
`setting.changed` event that holds the old value.
"""

from django.db import migrations

KEY = "base.mfa_required_roles"
# a frozen copy of the data file at this release
LABEL = "Who must use two-step sign-in"
HELP = (
    "everyone asks every person, with or without a role. Or name role codes, separate"
    "d by commas, to ask only those roles. Administrators always need it, so administrator must stay in such a list. Other built-in codes: developer, operations, functional_consultant."
)


def apply(apps, schema_editor):
    setting = apps.get_model("configuration", "Setting").objects.filter(key=KEY).first()
    if setting is None:  # a new database: the data file creates the row
        return
    setting.default, setting.label, setting.help = "everyone", LABEL, HELP
    old = setting.value
    if old is not None:
        setting.value = None
        apps.get_model("audit", "AuditEvent").objects.create(
            action="setting.changed",
            target_type="configuration.setting",
            target_id=str(setting.pk),
            detail={"key": KEY, "old": old, "new": "everyone"},
        )
    setting.save(update_fields=["default", "label", "help", "value"])


def back(apps, schema_editor):
    """The release before 0009 knows no list to choose from: it would keep the row and drop the list."""
    apps.get_model("configuration", "Setting").objects.filter(type="choice").delete()


class Migration(migrations.Migration):
    dependencies = [("configuration", "0009_values_by_type_and_help")]
    operations = [migrations.RunPython(apply, back)]
