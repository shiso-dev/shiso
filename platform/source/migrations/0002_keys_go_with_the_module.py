from django.db import migrations

KEYS = "shiso:source.repository."
LABEL = "source.repository"


def remove_rest(apps, schema_editor):
    """Runs when the module's data is deleted, for what lies in the tables of other modules. The
    numbers begin again after a new installation, so a history that stayed would show on another
    client's repository. The files of its messages go with the next clean-up of the chatter."""
    apps.get_model("vault", "Secret").objects.filter(name__startswith=KEYS).delete()
    for kind in ("Message", "Follower"):
        apps.get_model("mail", kind).objects.filter(model=LABEL).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("source", "0001_repository"),
        ("vault", "0001_initial"),
        ("mail", "0002_posting_and_followers"),
    ]

    operations = [migrations.RunPython(migrations.RunPython.noop, remove_rest)]
