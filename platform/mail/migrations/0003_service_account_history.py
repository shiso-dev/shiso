"""A service account has a history of its own now: move what was written under its person model."""

from typing import Any

from django.db import migrations

OLD, NEW = "accounts.user", "accounts.serviceaccount"


def move(apps: Any, schema_editor: Any) -> None:
    users = apps.get_model("accounts", "User").objects.filter(is_service_account=True)
    ids = [str(pk) for pk in users.values_list("pk", flat=True)]
    followers = apps.get_model("mail", "Follower").objects
    for record_id in ids:  # one follow per person and record
        already = followers.filter(model=NEW, record_id=record_id).values("person")
        followers.filter(model=OLD, record_id=record_id, person__in=already).delete()
    for name in ("Message", "Follower"):
        table = apps.get_model("mail", name).objects
        table.filter(model=OLD, record_id__in=ids).update(model=NEW)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0037_role_permission_name"),
        ("mail", "0002_posting_and_followers"),
    ]

    operations = [migrations.RunPython(move, migrations.RunPython.noop)]
