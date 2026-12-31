"""Fixed-clock TOTP helpers built on allauth's own functions (no extra dependency)."""

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import format_hotp_value, generate_totp_secret, hotp_value
from allauth.mfa.utils import decrypt, encrypt

from base.accounts.models import User

NOW = 1_800_000_000  # seconds; the TOTP period is 30


def add_totp(user: User) -> str:
    """Give `user` a TOTP authenticator directly (for tests that are not about enrolment). In bulk,
    because a saved one writes the audit row of somebody adding it. A person who has one keeps
    it."""
    held = Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).first()
    if held is not None:
        return str(decrypt(held.data["secret"]))
    secret: str = generate_totp_secret()
    Authenticator.objects.bulk_create(
        [Authenticator(user=user, type=Authenticator.Type.TOTP, data={"secret": encrypt(secret)})]
    )
    return secret


def code_at(secret: str, steps: int = 0) -> str:
    """The code valid `steps` periods after NOW."""
    return str(format_hotp_value(hotp_value(secret, NOW // 30 + steps)))


@contextmanager
def clock(steps: int = 0) -> Iterator[None]:
    """Fix only allauth's TOTP clock; sessions and rate limits keep real time."""
    with patch(
        "allauth.mfa.totp.internal.auth.time", SimpleNamespace(time=lambda: NOW + 30 * steps)
    ):
        yield
