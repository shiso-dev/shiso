import hashlib
from datetime import timedelta

INVITE_TOKEN_LIFETIME = timedelta(hours=72)


ADMINISTRATOR = "administrator"


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
