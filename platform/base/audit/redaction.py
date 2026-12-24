"""Removing configured secrets from text before it is logged or stored."""

import copy
import logging
import re
from collections.abc import Iterable
from typing import Any

from django.conf import settings

# A server's mark of a whole `odoo.conf`, made with a key that only root on that server has. It
# stands for a file that holds passwords, so no reader gets it.
FILE_MARK = "odoo_conf_fingerprint"


def cut_values(text: str, values: Iterable[str]) -> str:
    """`text` with *** for each value, and for each line of a value that has several: a key file is
    often printed one line at a time."""
    parts = {part.strip() for value in values for part in (value, *value.splitlines())}
    for part in sorted(parts - {""}, key=len, reverse=True):
        text = text.replace(part, "***")
    return text


def scrub_secrets(text: str) -> str:
    """Replace every configured secret value in `text` with ***."""
    secrets = (
        settings.SECRET_KEY,
        *(str(database.get("PASSWORD") or "") for database in settings.DATABASES.values()),
        *(key for keys in settings.SHISO_KEYS.values() for key in keys),
        *settings.SECRET_KEY_FALLBACKS,
    )
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return cut_values(text, settings.SHISO_RECOVERY_KEYS)


def scrub_document(value: Any) -> Any:
    """Scrub configured values and credential fields on read, including historical records."""
    if isinstance(value, dict):
        return {
            key: "***"
            if any(
                part in key.lower()
                for part in (
                    "password",
                    "secret",
                    "token",
                    "authorization",
                    "private_key",
                    "api_key",
                )
            )
            else scrub_document(item)
            for key, item in value.items()
            if key != FILE_MARK
        }
    if isinstance(value, list):
        return [scrub_document(item) for item in value]
    return scrub_secrets(value) if isinstance(value, str) else value


_API_TOKEN = re.compile(r"shiso_[0-9a-f]{8}_[A-Za-z0-9_-]{20,}")
_BEARER = re.compile(r"(?i)\b(bearer\s+)[^\s'\",;]+")
_AUTHORIZATION = re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\"|[^\r\n]*)")
_DSN_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s:/@]*):[^\s@]*@")
_PASSWORD_PAIR = re.compile(
    r"(?i)\b([\w-]*(?:password|passwd|pwd|secret|token|api[_-]?key)[\w-]*['\"]?\s*[:=]\s*)"
    r"('[^']*'|\"[^\"]*\"|[^\s&,;'\")]+)"
)


def scrub_error_text(text: str) -> str:
    """Remove secrets from an exception message, traceback or URL before it is stored or shown
    (decision 0132): configured secrets, API tokens, Authorization/Bearer values, DSN passwords
    and password-like key=value pairs. PostgreSQL stores no NUL, so one is replaced."""
    text = scrub_secrets(text.replace("\0", "\N{REPLACEMENT CHARACTER}"))
    text = _API_TOKEN.sub("shiso_***", text)
    text = _AUTHORIZATION.sub(r"\1***", text)
    text = _BEARER.sub(r"\1***", text)
    text = _DSN_PASSWORD.sub(r"\1:***@", text)
    return _PASSWORD_PAIR.sub(r"\1***", text)


class ScrubFilter(logging.Filter):
    """Handler filter: no log line carries a secret, including Django's own `django.request`
    record that holds the raw exception."""

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        clean = copy.copy(record)  # other handlers (and tests) keep the original
        clean.msg, clean.args = scrub_error_text(record.getMessage()), None
        if record.exc_info:
            clean.exc_text = scrub_error_text(logging.Formatter().formatException(record.exc_info))
            clean.exc_info = None
        elif record.exc_text:
            clean.exc_text = scrub_error_text(record.exc_text)
        return clean
