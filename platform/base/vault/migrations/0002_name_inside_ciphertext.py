"""Each secret is encrypted together with its name (`base.vault.crypto.seal`). A secret that no key
of `SHISO_VAULT_KEYS` opens stays as it is and is named: a lost key must not keep SHISO from being
upgraded. When the key is found later: put it back, `migrate vault 0001`, then `migrate`."""

from cryptography.fernet import InvalidToken
from django.db import migrations

from base.vault.crypto import SEALED, cipher, seal, unseal


def rewrite(rows, new_text):
    for row in rows.select_for_update():
        try:
            ciphertext = new_text(row)
        except InvalidToken:
            which = f"Secret {row.pk} ({row.name})"
            print(f"\n  {which}: no key of SHISO_VAULT_KEYS opens it; left as it is")
            continue
        if ciphertext is not None:
            rows.filter(pk=row.pk).update(ciphertext=ciphertext)  # `updated_at` stays


def tied(row):
    text = cipher("vault").decrypt(row.ciphertext.encode()).decode()
    return None if text.startswith(SEALED) else seal(row.name, text)


def untied(row):
    value = unseal(row.name, row.ciphertext)
    return None if value is None else cipher("vault").encrypt(value.encode()).decode()


def tie(apps, schema_editor):
    rewrite(apps.get_model("vault", "Secret").objects.all(), tied)


def untie(apps, schema_editor):
    rewrite(apps.get_model("vault", "Secret").objects.all(), untied)


class Migration(migrations.Migration):
    dependencies = [("vault", "0001_initial")]
    operations = [migrations.RunPython(tie, untie)]
