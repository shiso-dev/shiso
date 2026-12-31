"""A mail server's password is SHISO's own secret: it moves under the reserved start, where the
Secrets screen neither shows nor writes it (`base.vault.services.RESERVED`)."""

from django.db import migrations

from base.vault.crypto import rename

OLD, NEW = "mail_server.{}.password", "shiso:base.mail_server.{}.password"


def move(apps, old, new):
    pks = apps.get_model("mail_server", "MailServer").objects.values_list("pk", flat=True)
    rename(apps.get_model("vault", "Secret").objects, {old.format(p): new.format(p) for p in pks})


def forward(apps, schema_editor):
    move(apps, OLD, NEW)


def backward(apps, schema_editor):
    move(apps, NEW, OLD)


class Migration(migrations.Migration):
    dependencies = [("mail_server", "0002_outgoingmail"), ("vault", "0003_longer_names")]
    operations = [migrations.RunPython(forward, backward)]
