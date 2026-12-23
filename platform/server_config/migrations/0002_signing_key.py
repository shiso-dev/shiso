"""The key SHISO signs orders with is made when the module is installed and goes when its data is
deleted. Never made anywhere else: a lost key is not replaced silently, because every server would
refuse the new one."""

import base64

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.db import migrations

from base.vault.crypto import cipher

NAME = "shiso:server_config.signing_key"


def make_key(apps, schema_editor):
    seed = base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw())
    apps.get_model("vault", "Secret").objects.get_or_create(
        name=NAME,
        defaults={
            "description": "Signs orders for servers",
            "ciphertext": cipher("vault").encrypt(seed).decode(),
        },
    )


def remove_key(apps, schema_editor):
    apps.get_model("vault", "Secret").objects.filter(name=NAME).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("server_config", "0001_last_number"),
        ("vault", "0001_initial"),
    ]
    operations = [migrations.RunPython(make_key, remove_key)]
