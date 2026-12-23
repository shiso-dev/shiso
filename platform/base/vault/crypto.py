"""One key mechanism for everything SHISO encrypts in the database (AR51, decision 0170).

Each purpose has its own keys, kept outside the database in the environment (`SHISO_KEYS`, from
`SHISO_VAULT_KEYS` and `SHISO_IDEMPOTENCY_KEYS`); settings refuse one key shared by two purposes
or with the MFA key. The first key encrypts, any listed key decrypts, so a rotation lists the new
key first and the old one after it until `rotate_secret_keys` has re-encrypted every row.
"""

import hashlib

from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings


def cipher(purpose: str) -> MultiFernet:
    return MultiFernet([Fernet(key) for key in settings.SHISO_KEYS[purpose]])


def fingerprint(purpose: str, key: str) -> str:
    """Names a key without showing it. Backups keep it, so it depends on nothing else (not on
    SHISO_SECRET_KEY, which `salted_hmac` would add)."""
    return hashlib.sha256(f"{purpose}:{key}".encode()).hexdigest()[:16]
