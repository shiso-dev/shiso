"""One key mechanism for everything SHISO encrypts in the database (AR51, decision 0170).

Each purpose has its own keys, kept outside the database in the environment (`SHISO_KEYS`, from
`SHISO_VAULT_KEYS` and `SHISO_IDEMPOTENCY_KEYS`); settings refuse one key shared by two purposes
or with the MFA key. The first key encrypts, any listed key decrypts, so a rotation lists the new
key first and the old one after it until `rotate_secret_keys` has re-encrypted every row.
"""

import hashlib
import json

from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings

# In front of the name in everything `seal` encrypts, so that a text which carries any name at all
# is never taken for one of an earlier release, which carried none.
SEALED = "shiso-secret-v1\n"


def cipher(purpose: str) -> MultiFernet:
    return MultiFernet([Fernet(key) for key in settings.SHISO_KEYS[purpose]])


def fingerprint(purpose: str, key: str) -> str:
    """Names a key without showing it. Backups keep it, so it depends on nothing else (not on
    SHISO_SECRET_KEY, which `salted_hmac` would add)."""
    return hashlib.sha256(f"{purpose}:{key}".encode()).hexdigest()[:16]


def seal(name: str, value: str) -> str:
    """Encrypt a secret together with its name, so that the text is worth nothing in another row."""
    return cipher("vault").encrypt(f"{SEALED}{json.dumps(name)}{value}".encode()).decode()


def unseal(name: str, ciphertext: str) -> str | None:
    """The value, or None when the text was not encrypted for this name. It returns None and does
    not raise, and it does not parse, because an error would carry the value along."""
    text = cipher("vault").decrypt(ciphertext.encode()).decode()
    head = SEALED + json.dumps(name)
    return text.removeprefix(head) if text.startswith(head) else None
