"""What is stored for a channel is SHISO's own secret, whatever its kind calls it: it moves under
the reserved start, where the Secrets screen neither shows nor writes it
(`base.vault.services.RESERVED`)."""

from django.db import migrations

from base.vault.crypto import rename

OLD, NEW = "monitoring.channel.{}.", "shiso:monitoring.channel.{}."


def move(apps, old, new):
    rows = apps.get_model("vault", "Secret").objects
    for pk in apps.get_model("monitoring", "Channel").objects.values_list("pk", flat=True):
        was, now = old.format(pk), new.format(pk)
        names = rows.filter(name__startswith=was).values_list("name", flat=True)
        rename(rows, {name: now + name.removeprefix(was) for name in names})


def forward(apps, schema_editor):
    move(apps, OLD, NEW)


def backward(apps, schema_editor):
    move(apps, NEW, OLD)


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0012_mail_queue"), ("vault", "0003_longer_names")]
    operations = [migrations.RunPython(forward, backward)]
