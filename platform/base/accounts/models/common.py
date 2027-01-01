import hashlib
import secrets

ADMINISTRATOR = "administrator"


def new_token(prefix: str) -> str:
    """`shiso_<prefix>_<256 random bits>`, the form of a bearer secret: logs and error records
    show it as `shiso_***` (`base/audit/redaction.py`). The prefix, 8 hexadecimal digits, is no
    secret."""
    return f"shiso_{prefix}_{secrets.token_urlsafe(32)}"


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
