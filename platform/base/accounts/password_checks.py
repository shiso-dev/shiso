"""SHISO's own rules for a new password, as a password validator, so that every page that sets one
follows them: the words of this installation do not count towards the length, and a password known
from a data leak is refused.

The leaks are looked up with Have I Been Pwned's range service: SHISO sends the first 5 characters
of the password's SHA-1 hash and compares the rest here with the few thousand hashes that come back.
Without an answer the password is judged by the other rules, and the page and the log say so."""

import hashlib
import logging
import re
import socket
from http.client import HTTPException, HTTPSConnection
from typing import Any
from urllib.parse import urlsplit

from allauth.core import context
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError

from base.configuration.values import settings_value
from base.deadline import Tether, run_within

logger = logging.getLogger(__name__)

SERVICE = "api.pwnedpasswords.com"
TIMEOUT = 2  # seconds, for the whole lookup
SHORTEST_WORD = 4  # "com" or a two-letter username would refuse good passwords
_ROW = re.compile(r"[0-9A-F]{35}:[0-9]+")  # the rest of a hash, and how often it was seen


class _Connection(HTTPSConnection):
    """Its socket is held by the tether from the start, so the time limit always ends it."""

    def __init__(self, tether: Tether) -> None:
        super().__init__(SERVICE, timeout=TIMEOUT)
        self.tether = tether

    def connect(self) -> None:
        raw = self.tether.hold(socket.create_connection((self.host, self.port), self.timeout))
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)  # type: ignore[attr-defined]


def ask(prefix: str) -> str:
    """The service's answer for the first 5 characters of a hash."""
    tether = Tether()

    def work() -> str:
        connection = _Connection(tether)
        try:
            # Padding: the size of the answer does not tell a listener which characters were sent.
            headers = {"User-Agent": "SHISO", "Add-Padding": "true"}
            connection.request("GET", f"/range/{prefix}", headers=headers)
            response = connection.getresponse()
            body = response.read()
        finally:
            connection.close()
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        return body.decode("ascii")

    return run_within(TIMEOUT, tether, work)


def _is_leaked(password: str) -> bool:
    digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
    rows = ask(digest[:5]).split()
    if not rows or not all(_ROW.fullmatch(row) for row in rows):
        raise ValueError("not an answer of the service")
    seen = dict(row.split(":") for row in rows)
    return int(seen.get(digest[5:], 0)) > 0  # a padding row has the count 0


def _own_words(user: Any) -> list[str]:
    host = urlsplit(settings.SHISO_BASE_URL).hostname or ""
    username = user.get_username() if user else ""
    words = {"shiso", host, *host.split("."), username.lower()}
    return sorted((w for w in words if len(w) >= SHORTEST_WORD), key=len, reverse=True)


class OwnPasswordRules:
    def validate(self, password: str, user: Any = None) -> None:
        rest, found = re.subn("|".join(map(re.escape, _own_words(user))), "", password.lower())
        if found and len(rest) < int(settings_value("base.password_min_length")):
            raise ValidationError(
                "This password is mostly your username, the word shiso or the address of this "
                "SHISO. Choose another one.",
                code="password_own_words",
            )
        if not settings_value("base.password_leak_check"):
            return
        try:
            leaked = _is_leaked(password)
        except (OSError, HTTPException, ValueError) as exc:
            logger.warning("A new password was not checked for leaks: %s", type(exc).__name__)
            if context.request is not None:
                context.request.leak_check_skipped = True
            return
        if leaked:
            raise ValidationError(
                "This password is known from a data leak. Choose another one.",
                code="password_leaked",
            )

    def password_changed(self, password: str, user: Any = None) -> None:
        """Django calls this once the new password is saved."""
        if getattr(context.request, "leak_check_skipped", False):
            messages.warning(
                context.request,
                "The new password could not be checked against known data leaks: the service that "
                "knows them did not answer.",
            )

    def get_help_text(self) -> str:
        length = settings_value("base.password_min_length")
        text = (
            f"Use at least {length} characters, not counting your username, shiso or "
            "this SHISO's address."
        )
        if settings_value("base.password_leak_check"):
            text += (
                " Passwords from data leaks are refused; SHISO asks a public service without "
                "sending yours."
            )
        return text


# Django's validators that our own sentences already speak for; the length is in OwnPasswordRules.
_SAID_HERE = (
    password_validation.UserAttributeSimilarityValidator,
    password_validation.CommonPasswordValidator,
    password_validation.MinimumLengthValidator,
)


def password_rules() -> str:
    """What the new-password field says: every configured rule, in short sentences."""
    rules = [
        validator.get_help_text()
        for validator in password_validation.get_default_password_validators()
        if not isinstance(validator, _SAID_HERE)
    ]
    common = "Common passwords, and ones like your name, username or e-mail, are refused."
    return " ".join([*rules, common])
