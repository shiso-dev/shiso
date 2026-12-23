"""0002 encrypts the key without its name, and where the vault's own migration ran before it, nothing
has tied the two yet. 0002 itself stays as it is: it has run on installed databases."""

from importlib import import_module

from django.db import migrations

vault = import_module("base.vault.migrations.0002_name_inside_ciphertext")
NAME = import_module("server_config.migrations.0002_signing_key").NAME


def tie_key(apps, schema_editor):
    rows = apps.get_model("vault", "Secret").objects.filter(name=NAME)
    vault.rewrite(rows, vault.tied)


class Migration(migrations.Migration):
    dependencies = [
        ("server_config", "0002_signing_key"),
        ("vault", "0002_name_inside_ciphertext"),
    ]
    operations = [migrations.RunPython(tie_key, migrations.RunPython.noop)]
